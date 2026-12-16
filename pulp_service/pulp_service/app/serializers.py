import importlib
import json
import logging
import math
from gettext import gettext as _

from jsonschema import ValidationError, validate
from rest_framework import serializers
from rest_framework.validators import UniqueValidator

from pulpcore.app.models import Repository
from pulpcore.plugin.models import ContentGuard, PulpTemporaryFile
from pulpcore.plugin.serializers import (
    ContentGuardSerializer,
    DetailRelatedField,
    GetOrCreateSerializerMixin,
    IdentityField,
    ModelSerializer,
    RepositoryVersionRelatedField,
    ValidateFieldsMixin,
)

from pulp_service.app.constants import (
    NPM_PACKAGE_LOCK_SCHEMA,
    OSV_RH_ECOSYSTEM_CPES_LABEL,
    OSV_RH_ECOSYSTEM_LABEL,
    PYTHON_REPOSITORY_PULP_TYPE,
    SUPPORTED_PROFILERS,
)
from pulp_service.app.content_view_serializers import (  # noqa: F401
    ContentViewDistributionStatusSerializer,
    ContentViewErrataSerializer,
    ContentViewModuleStreamSerializer,
    ContentViewPackageEnvironmentSerializer,
    ContentViewPackageGroupSerializer,
    ContentViewPackageNameSerializer,
    ContentViewPackageSerializer,
    ContentViewSerializer,
    ContentViewUpdateReferenceSerializer,
)
from pulp_service.app.guard_jq import constant_string_jq_filter_value
from pulp_service.app.guard_jq import validate_jq_filter as _validate_jq_filter
from pulp_service.app.models import (
    AndGateContentGuard,
    FeatureContentGuard,
    KesselContentGuard,
    PyPIYankMonitor,
    TaskProfilingConfig,
    VulnerabilityReport,
    YankedPackageReport,
)

_logger = logging.getLogger(__name__)


class PublicDebugAuthenticationHeadersSerializer(serializers.Serializer):
    """Safe, non-sensitive diagnostics returned by the public auth debug endpoint."""

    x_rh_identity_present = serializers.BooleanField()
    x_pulp_vpn_verified = serializers.BooleanField(
        help_text="Whether the trusted X-Pulp-VPN-Verified assertion reached Pulp."
    )
    x_pulp_vpn_access_present = serializers.BooleanField()


class FeatureContentGuardSerializer(ContentGuardSerializer, GetOrCreateSerializerMixin):
    """
    A serializer for FeatureContentGuard.
    """

    features = serializers.ListField(
        child=serializers.CharField(),
        help_text=_("The list of features required to access the content."),
    )
    # Stricter than HeaderContentGuard, deliberately: this guard needs the filter to extract an
    # account id, so a guard without one is unusable. Declaring the field here makes DRF reject
    # an omitted value (field validators are skipped for an omitted optional field) and a blank
    # one (the insecure-processing setting bypasses validate_jq_filter, not the field).
    jq_filter = serializers.CharField(
        help_text=_(
            "A dotted path, constant string literal or restricted-grammar filter used to "
            "extract the account id from the Base64 decoded JSON header."
        ),
        allow_null=False,
        allow_blank=False,
        required=True,
    )

    def validate_jq_filter(self, value):
        # Same policy as HeaderContentGuardSerializer: the content app evaluates this guard's
        # jq_filter, so the API must not accept a filter the content app would reject.
        if not value:
            # Belt and braces with the field declaration: this also rejects a blank value while
            # the insecure setting is on, since that setting skips the policy check.
            raise serializers.ValidationError(_("A feature guard needs a jq_filter to extract the account id."))
        if constant_string_jq_filter_value(value) is not None:
            # A constant ignores the header, so every requester would be checked against the same
            # account. That is the correct idiom for HeaderContentGuard (a presence-only
            # sentinel) but meaningless here, where the value *is* the identity to authorize.
            raise serializers.ValidationError(
                _(
                    "A feature guard's jq_filter must derive the account id from the request "
                    "header; a constant value would authorize every requester as one account."
                )
            )
        return _validate_jq_filter(self, value)

    class Meta(ContentGuardSerializer.Meta):
        model = FeatureContentGuard
        fields = (*ContentGuardSerializer.Meta.fields, "header_name", "jq_filter", "features")


class KesselContentGuardSerializer(ContentGuardSerializer, GetOrCreateSerializerMixin):
    """
    A serializer for KesselContentGuard.
    """

    permission = serializers.CharField(
        help_text=_(
            "Kessel permission the requesting principal must have on its org's default workspace, "
            "e.g. content_sources_repository_view."
        ),
    )

    class Meta(ContentGuardSerializer.Meta):
        model = KesselContentGuard
        fields = (*ContentGuardSerializer.Meta.fields, "permission")


class AndGateContentGuardSerializer(ContentGuardSerializer, GetOrCreateSerializerMixin):
    """
    A serializer for AndGateContentGuard.
    """

    guards = DetailRelatedField(
        many=True,
        required=False,
        help_text=_("List of ContentGuards; access is permitted only if ALL of them permit."),
        view_name_pattern=r"contentguards(-.*/.*)?-detail",
        queryset=ContentGuard.objects.all(),
    )

    class Meta(ContentGuardSerializer.Meta):
        model = AndGateContentGuard
        fields = (*ContentGuardSerializer.Meta.fields, "guards")


class VulnerabilityReportSerializer(ModelSerializer):
    """
    A serializer for the VulnerabilityReport Model.
    """

    vulns = serializers.JSONField()
    pulp_href = IdentityField(view_name="vuln_report-detail")

    class Meta:
        model = VulnerabilityReport
        fields = (*ModelSerializer.Meta.fields, "vulns")


class YankedPackageReportSerializer(ModelSerializer):
    """
    A serializer for the YankedPackageReport Model.
    """

    class Meta:
        model = YankedPackageReport
        fields = ("pulp_created", "pulp_last_updated", "report", "repository_name")


class PyPIYankMonitorSerializer(ModelSerializer):
    """
    A serializer for the PyPIYankMonitor Model.
    """

    pulp_href = IdentityField(view_name="pypi_yank_monitor-detail")
    repository = DetailRelatedField(
        view_name_pattern=r"repositories(-.*/.*)-detail",
        queryset=Repository.objects.all(),
        required=False,
        allow_null=True,
    )
    repository_version = RepositoryVersionRelatedField(
        required=False,
        allow_null=True,
    )

    def validate(self, data):
        repo = data.get("repository")
        repo_version = data.get("repository_version")
        if bool(repo) == bool(repo_version):
            raise serializers.ValidationError(
                _("Exactly one of 'repository' or 'repository_version' must be specified.")
            )
        if repo and repo.pulp_type != PYTHON_REPOSITORY_PULP_TYPE:
            raise serializers.ValidationError(_("Only Python repositories can be monitored for PyPI yanking."))
        if repo_version and repo_version.repository.pulp_type != PYTHON_REPOSITORY_PULP_TYPE:
            raise serializers.ValidationError(_("Only Python repository versions can be monitored for PyPI yanking."))
        return data

    class Meta:
        model = PyPIYankMonitor
        fields = (
            *ModelSerializer.Meta.fields,
            "name",
            "description",
            "pulp_labels",
            "repository",
            "repository_version",
            "last_checked",
        )


class ContentScanSerializer(serializers.Serializer, ValidateFieldsMixin):
    """
    A serializer for package scan.
    """

    repo_version = RepositoryVersionRelatedField(
        required=False,
        allow_null=True,
        help_text=_("RepositoryVersion HREF with the packages to be checked."),
    )
    package_json = serializers.FileField(
        required=False,
        allow_null=True,
        help_text=_("package-lock.json file with the definition of dependencies to be checked."),
    )

    def validate(self, data):
        data = super().validate(data)
        if bool(repo_ver := data.get("repo_version")) == bool(pkg_json := data.get("package_json")):
            raise serializers.ValidationError(_("Exactly one of 'repo_version' or 'package_json' must be specified."))

        # no more validations needed for pkg_json
        if pkg_json:
            return data

        # for rpm repositories we need to verify the repository labels
        if repo_ver.repository.pulp_type == "rpm.rpm" and not self._validate_rpm_repo_expected_fields(
            repo_ver.repository
        ):
            raise serializers.ValidationError(
                _("Repository ecosystem not supported or does not contain the expected labels.")
            )

        return data

    def _validate_rpm_repo_expected_fields(self, repo):
        """
        verify if the label 'osv.dev ecosystem' == 'Red Hat'
        verify if len(label['osv.dev cpe']) > 0
        """
        # for now, we are only supporting 'Red Hat' for rpms
        if repo.pulp_labels.get(OSV_RH_ECOSYSTEM_LABEL) == "Red Hat" and (
            cpes := repo.pulp_labels.get(OSV_RH_ECOSYSTEM_CPES_LABEL)
        ):
            # 'osv.dev cpe' must be provided for Red Hat ecosystem
            return len(cpes) > 0
        return False

    def verify_file(self):
        uploaded_file = self.validated_data["package_json"]
        temp_file = PulpTemporaryFile.init_and_validate(uploaded_file, None)
        try:
            lock_file_content_json = json.load(uploaded_file)
            validate(instance=lock_file_content_json, schema=NPM_PACKAGE_LOCK_SCHEMA)
            temp_file.save()
        except ValidationError as validation_err:
            raise serializers.ValidationError(
                _(f"Invalid package-lock.json: {validation_err.message}")
            ) from validation_err
        except json.JSONDecodeError as exc:
            raise serializers.ValidationError(_("Invalid JSON format.")) from exc

        return temp_file.pk


class NpmManifestBackfillSerializer(serializers.Serializer):
    """Request body for the npm manifest backfill endpoint."""

    repository = serializers.CharField(
        help_text="Npm repository href or UUID.",
    )
    overwrite = serializers.BooleanField(
        default=False,
        required=False,
        help_text="Replace existing manifests instead of only filling empty ones.",
    )


class ProbabilityField(serializers.FloatField):
    """A FloatField that rejects booleans and non-finite values and enforces the 0.0-1.0 range.

    Validation lives in the field (rather than a ``validate_*`` method) so booleans and NaN are
    caught at conversion time: DRF's FloatField otherwise coerces ``True``/``False`` to ``1.0``/
    ``0.0`` and accepts ``NaN`` (for which ``value < 0`` and ``value > 1`` are both false), silently
    storing a non-numeric or out-of-range value. Errors are keyed to the field, so the API returns
    a 400 that names it.
    """

    def to_internal_value(self, data):
        if isinstance(data, bool):
            raise serializers.ValidationError(_("A valid number is required."))
        value = super().to_internal_value(data)
        if not math.isfinite(value):
            raise serializers.ValidationError(_("A valid finite number is required."))
        if value < 0.0 or value > 1.0:
            raise serializers.ValidationError(_("Must be in the inclusive range 0.0 to 1.0."))
        return value


class TaskProfilingConfigSerializer(ModelSerializer):
    """
    A serializer for the TaskProfilingConfig model.

    Every supplied parameter is validated; an invalid request is rejected with a 400
    that names the offending field (PULP-2862).
    """

    pulp_href = IdentityField(view_name="task_profiling_config-detail")
    # name/probability are validated server-side (validate_* below) rather than via field
    # constraints (min_length / min_value / max_value). Field-level constraints are emitted
    # into the OpenAPI schema and enforced client-side by the generated bindings, which would
    # pre-empt the server and prevent it from returning the 400 the API contract specifies.
    name = serializers.CharField(
        allow_blank=True,
        validators=[UniqueValidator(queryset=TaskProfilingConfig.objects.all())],
        help_text=_("Unique, non-empty name for the configuration."),
    )
    repository = DetailRelatedField(
        view_name_pattern=r"repositories(-.*/.*)-detail",
        queryset=Repository.objects.all(),
        help_text=_("The repository to profile the task against."),
    )
    task_name = serializers.CharField(
        help_text=_("Dotted path of a registered, dispatchable task to profile."),
    )
    probability = ProbabilityField(
        help_text=_("Sampling probability in the inclusive range 0.0 to 1.0."),
    )
    profilers = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=False,
        help_text=_(
            "Non-empty list of profiler names; each must be one of: " + ", ".join(sorted(SUPPORTED_PROFILERS)) + "."
        ),
    )

    def validate_name(self, value):
        """Reject a blank/whitespace-only name (uniqueness is enforced by UniqueValidator)."""
        if not value.strip():
            raise serializers.ValidationError(_("This field may not be blank."))
        return value

    def validate_task_name(self, value):
        """Reject any task name that is not a known, dispatchable task.

        pulpcore has no task registry; a task is identified by the dotted path it is
        dispatched with and resolved at run time via importlib (see
        pulpcore.tasking.tasks._load_function). So "dispatchable" means the dotted path
        imports to a callable. importlib is used directly to avoid importing pulpcore
        internals / pulpcore.app from the plugin.
        """
        module_name, _sep, attr = value.rpartition(".")
        if not module_name or not attr:
            raise serializers.ValidationError(
                _("'%s' is not a valid task name (expected a dotted module path).") % value
            )
        try:
            module = importlib.import_module(module_name)
            func = getattr(module, attr)
        except (ImportError, AttributeError, ValueError) as exc:
            raise serializers.ValidationError(_("'%s' is not a known, dispatchable task.") % value) from exc
        if not callable(func):
            raise serializers.ValidationError(_("'%s' is not a known, dispatchable task.") % value)
        return value

    def validate_profilers(self, value):
        """Reject duplicates and any entry outside the fixed supported set."""
        if len(value) != len(set(value)):
            raise serializers.ValidationError(_("Duplicate profiler names are not allowed."))
        invalid = [p for p in value if p not in SUPPORTED_PROFILERS]
        if invalid:
            raise serializers.ValidationError(
                _("Unsupported profiler(s): %(bad)s. Supported profilers are: %(ok)s.")
                % {"bad": ", ".join(invalid), "ok": ", ".join(sorted(SUPPORTED_PROFILERS))}
            )
        return value

    class Meta:
        model = TaskProfilingConfig
        fields = (
            *ModelSerializer.Meta.fields,
            "name",
            "repository",
            "task_name",
            "probability",
            "profilers",
        )
