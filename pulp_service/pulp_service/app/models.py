import json
import logging
from base64 import b64decode
from binascii import Error as Base64DecodeError
from gettext import gettext as _

from django.conf import settings
from django.contrib.postgres.fields import ArrayField, HStoreField
from django.db import models

from pulpcore.app.models import HeaderContentGuard
from pulpcore.plugin.models import AutoAddObjPermsMixin, BaseModel, ContentGuard
from pulpcore.plugin.util import get_domain_pk

from pulp_service.app.content_view_models import ContentView, ContentViewSearchScope  # noqa: F401
from pulp_service.app.features_service import check_subscription
from pulp_service.app.guard_jq import constant_string_jq_filter_value, evaluate_guard_filter
from pulp_service.app.kessel import check_permission
from pulp_service.exceptions import AuthenticationError

_logger = logging.getLogger(__name__)


class FeatureContentGuard(HeaderContentGuard, AutoAddObjPermsMixin):
    features = ArrayField(models.TextField())

    def check_feature(self, account_id):
        """
        Returns whether ``account_id`` has all of ``self.features``, per the Features Service.

        Delegates to check_subscription(), which caches results so that callers checking
        the same (account_id, features) pair share cache entries. May raise PermissionError
        if the Features Service call fails.
        """
        return check_subscription(account_id, self.features)

    def permit(self, request):
        try:
            header_content = request.headers[self.header_name]
        except KeyError:
            if self.header_name.casefold() == "x-rh-identity":
                _logger.info("Authentication required. Header %s not found.", self.header_name)
                raise AuthenticationError(_("Authentication required.")) from None

            _logger.exception("Access not allowed. Header %s not found.", self.header_name)
            raise PermissionError(_("Access denied.")) from None

        try:
            header_decoded_content = b64decode(header_content)
        except ValueError as exc:
            # binascii.Error (bad padding) is a ValueError, as is non-ASCII input.
            _logger.debug("Access not allowed - Header content is not Base64 encoded.")
            raise PermissionError(_("Access denied.")) from exc

        if settings.AUTHENTICATION_HEADER_DEBUG:
            try:
                debug_value = json.loads(header_decoded_content)
            except (ValueError, RecursionError):
                # RecursionError is not a ValueError: deeply nested JSON used to escape here as
                # a 500 before evaluate_guard_filter() could deny it.
                debug_value = header_decoded_content
            _logger.info("Authentication Header Debug enabled: %s", debug_value)

        if not self.jq_filter:
            # This guard needs a filter to extract the account id from the header; without one
            # it could only ever deny, so report it as a misconfiguration rather than a denial.
            _logger.warning(
                "FeatureContentGuard %s (%s) has no jq_filter and cannot extract an account id.",
                self.name,
                self.pulp_id,
            )
            raise PermissionError(_("ContentGuard misconfigured."))

        if constant_string_jq_filter_value(self.jq_filter) is not None:
            # A constant ignores the header, so every requester would be authorized as the same
            # account. Fine for HeaderContentGuard's presence-only sentinel, meaningless here.
            _logger.warning(
                "FeatureContentGuard %s (%s) has a constant jq_filter and cannot extract an "
                "account id from the request.",
                self.name,
                self.pulp_id,
            )
            raise PermissionError(_("ContentGuard misconfigured."))

        # Evaluated through the same restricted policy as HeaderContentGuard: jq_filter is user
        # supplied, so compiling it directly here would let a guard author run arbitrary jq in
        # the content app regardless of the insecure-processing setting (CVE-2026-123084).
        # evaluate_guard_filter() also denies on jq errors instead of letting them escape as 500s.
        header_value = evaluate_guard_filter(self, header_decoded_content)

        account_allowed = self.check_feature(header_value)

        if not account_allowed:
            _logger.warning("Access not allowed - Features not available for the user.")
            raise PermissionError(_("Access denied."))

        return

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"
        permissions = (
            (
                "manage_roles_featurecontentguard",
                "Can manage role assignments on Feature ContentGuard",
            ),
        )


class AndGateContentGuard(ContentGuard, AutoAddObjPermsMixin):
    """
    Content guard that permits access only when ALL of its sub-guards permit.

    Unlike pulpcore's CompositeContentGuard (which permits if ANY guard permits),
    every guard in ``guards`` must permit for access to be granted. With no guards
    configured, access is denied (fail-closed).
    """

    TYPE = "andgate"

    guards = models.ManyToManyField(ContentGuard, related_name="+", symmetrical=False)

    def permit(self, request):
        """
        Permit only if every content-guard permits (AND).

        Every guard is evaluated (no short-circuit) so the denial reason is independent of
        guard order: an AuthenticationError (missing identity, answered with a 401 challenge)
        is raised in preference to a plain PermissionError (403), letting an unauthenticated
        client retry with credentials. This mirrors pulpcore's patched CompositeContentGuard.

        Raises:
            AuthenticationError: when a sub-guard needs authentication (takes precedence).
            PermissionError: when any sub-guard denies, or when no guards are configured.
        """
        guards = self.guards.all()
        if not guards:
            raise PermissionError(_("Access denied. AndGateContentGuard has no guards configured."))
        authentication_error = None
        permission_error = None
        for guard in guards:
            try:
                guard.cast().permit(request)
            except AuthenticationError as ae:
                if authentication_error is None:
                    authentication_error = ae
            except PermissionError as pe:
                if permission_error is None:
                    permission_error = pe
        if authentication_error is not None:
            raise authentication_error
        if permission_error is not None:
            raise permission_error

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"
        permissions = (
            (
                "manage_roles_andgatecontentguard",
                "Can manage role assignments on AndGate ContentGuard",
            ),
        )


def _principal_from_identity_header(request):
    """
    Return ``(org_id, user_id)`` from the request's ``x-rh-identity`` header.

    Raises AuthenticationError when the header is missing, PermissionError when it can't be
    parsed or carries no user/service-account principal.
    """
    header = request.headers.get("x-rh-identity")
    if header is None:
        raise AuthenticationError(_("Authentication required."))
    try:
        identity = json.loads(b64decode(header))["identity"]
        org_id = identity.get("org_id") or identity.get("internal", {}).get("org_id")
        principal_key = {"User": "user", "ServiceAccount": "service_account"}.get(identity.get("type"))
        user_id = identity.get(principal_key, {}).get("user_id") if principal_key else None
    except (Base64DecodeError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        _logger.info("Kessel guard: unparsable x-rh-identity (%s)", type(exc).__name__)
        raise PermissionError(_("Access denied.")) from exc
    if not (org_id and user_id):
        _logger.info("Kessel guard: x-rh-identity missing org_id or user_id (type=%r)", identity.get("type"))
        raise PermissionError(_("Access denied."))
    return str(org_id), str(user_id)


class KesselContentGuard(ContentGuard, AutoAddObjPermsMixin):
    """
    Content guard that permits access only when Kessel grants ``permission`` to the requesting
    principal on its org's default workspace (e.g. ``content_sources_repository_view``).

    Fails closed: any error talking to RBAC/Kessel denies access.
    """

    TYPE = "kessel"

    permission = models.TextField()

    def permit(self, request):
        org_id, user_id = _principal_from_identity_header(request)
        try:
            allowed = check_permission(org_id, user_id, self.permission)
        except Exception as exc:
            # permit() must only raise PermissionError/AuthenticationError (pulpcore's handler contract).
            # check_permission already logged the failure with its step and workspace.
            raise PermissionError(_("Access denied.")) from exc
        if not allowed:
            raise PermissionError(_("Access denied."))

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"
        permissions = (("manage_roles_kesselcontentguard", "Can manage role assignments on Kessel ContentGuard"),)


class YankedPackageReport(BaseModel):
    """
    Stores the result of a PyPI yank check for Python packages stored in Pulp.
    """

    report = models.JSONField()
    monitor = models.ForeignKey(
        "PyPIYankMonitor",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reports",
    )
    repository_name = models.TextField(null=True, blank=True)  # noqa: DJ001

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"


class PyPIYankMonitor(BaseModel, AutoAddObjPermsMixin):
    """
    Registers a Python repository or repository version for daily PyPI yank monitoring.
    Exactly one of repository or repository_version must be set.
    """

    name = models.TextField(db_index=True, unique=True)
    description = models.TextField(null=True, blank=True)  # noqa: DJ001
    pulp_labels = HStoreField(default=dict)
    repository = models.ForeignKey("core.Repository", on_delete=models.CASCADE, null=True, blank=True)
    repository_version = models.ForeignKey("core.RepositoryVersion", on_delete=models.CASCADE, null=True, blank=True)
    last_checked = models.DateTimeField(null=True, blank=True)

    def get_repo_version_and_name(self):
        """Return (repository_version, repository_name) for this monitor.

        If pinned to a version, return it directly. Otherwise return the latest
        complete version of the repository.
        """
        if self.repository_version:
            return self.repository_version, self.repository_version.repository.name
        latest = self.repository.versions.complete().latest("number")
        return latest, self.repository.name

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"
        permissions = [
            ("manage_roles_pypiyankmonitor", "Can manage roles on PyPI yank monitors"),
        ]


class VulnerabilityReport(BaseModel, AutoAddObjPermsMixin):
    """
    Model used in vulnerability report.
    """

    vulns = models.JSONField()
    pulp_domain = models.ForeignKey("core.Domain", default=get_domain_pk, on_delete=models.CASCADE)

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"
        permissions = [
            ("manage_roles_vulnerabilityreport", "Can manage roles on vulnerability reports"),
        ]


class TaskProfilingConfig(BaseModel):
    """
    Stores a configuration describing how a particular task should be profiled.

    PULP-2862 scope is the API surface and persistence only: creating a configuration
    through the REST API stores it and makes it manageable, but nothing in the
    worker/task dispatch or execution path reads or acts on it yet. Wiring the
    configuration into task execution (probability sampling and runtime enabling of
    profilers) is tracked separately by PULP-2863.

    Management is superuser-only, enforced by TaskProfilingConfigViewSet's access policy;
    the model therefore needs no per-object RBAC roles. ``name`` is globally unique.
    """

    name = models.TextField(db_index=True, unique=True)
    repository = models.ForeignKey("core.Repository", on_delete=models.CASCADE)
    task_name = models.TextField()
    probability = models.FloatField()
    profilers = ArrayField(models.TextField())

    class Meta:
        default_related_name = "%(app_label)s_%(model_name)s"
