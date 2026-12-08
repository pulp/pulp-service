"""Authenticate and authorize the container registry (``/v2/``) like the rest of pulp-service.

With ``TOKEN_AUTH_DISABLED``, pulp_container authenticates every registry view with
``RegistryAuthentication`` (local Basic auth only) and authorizes with ``RegistryPermission``
(anyone may read, only superusers may write), and ``/v2/_catalog`` lists every distribution of
every domain. The gateway identity in ``X-RH-IDENTITY`` is never read on ``/v2/``.

This module overrides pulp_container from ``PulpServicePluginAppConfig.ready()``:

* authentication uses ``DEFAULT_AUTHENTICATION_CLASSES``, so ``/v2/`` resolves the same
  ``org_id|username`` user (and ``rh-org-<org_id>`` group) as ``/api/pulp/``;
* every request needs an authenticated user;
* reads are allowed by ``can_read_repository`` and the catalog only lists what the user can read;
* writes are allowed for superusers and for users whose domain, namespace or distribution roles
  grant push, evaluated by pulp_container's own ``PermissionChecker``.

Reads deliberately do not use pulp_container's ``has_pull_permissions``: it lets any user pull a
distribution with ``private=False``, which is the default for distributions created by a push, so
it would expose every pushed image to every tenant.

With token auth enabled the upstream behaviour is left untouched.
"""

import logging

from django.conf import settings
from django.db.models import Q
from rest_framework.permissions import BasePermission
from rest_framework.settings import api_settings

from pulpcore.plugin.models import Domain
from pulpcore.plugin.util import get_objects_for_user

from pulp_service.app.access_policy import PulpServiceAccessPolicy

_logger = logging.getLogger(__name__)

PUBLIC_DOMAIN_PREFIX = "public-"
DOMAIN_READ_PERMISSIONS = ("container.view_containerdistribution", "container.pull_containerdistribution")
DISTRIBUTION_PULL_PERMISSION = "container.pull_containerdistribution"
NAMESPACE_PULL_PERMISSION = "container.namespace_pull_containerdistribution"


def _token_auth_disabled():
    return settings.get("TOKEN_AUTH_DISABLED", False)


def _readonly_group_domains(user):
    """Domains a DOMAIN_ACCESS_POLICIES ``readonly_group`` opens to this user."""
    policies = PulpServiceAccessPolicy._get_domain_policies()
    groups = {policy["readonly_group"] for policy in policies.values() if policy.get("readonly_group")}
    if not groups:
        return set()
    member_of = set(user.groups.filter(name__in=groups).values_list("name", flat=True))
    return {name for name, policy in policies.items() if policy.get("readonly_group") in member_of}


def _reads_everything(user):
    return user.is_superuser or PulpServiceAccessPolicy._is_admin_readonly(user)


def can_read_repository(user, full_path):
    """
    Return whether ``user`` may read the repository at ``<domain>/<base_path>``.

    Mirrors the read rules of ``PulpServiceAccessPolicy``: superusers and admin-readonly members
    read everything, ``public-*`` domains are readable by any authenticated user, a
    ``DOMAIN_ACCESS_POLICIES`` readonly group reads its domain, and otherwise the user needs a
    role on the domain (``service.domain_admin`` / ``service.domain_viewer`` or a container role
    assigned domain-wide), on the distribution, or on its namespace.
    """
    if _reads_everything(user):
        return True

    domain_name, _, base_path = full_path.partition("/")
    domain = Domain.objects.filter(name=domain_name).first()
    if domain is None or not base_path:
        return False
    if domain.name.startswith(PUBLIC_DOMAIN_PREFIX) or domain.name in _readonly_group_domains(user):
        return True
    if any(user.has_perm(perm) or user.has_perm(perm, domain) for perm in DOMAIN_READ_PERMISSIONS):
        return True

    from pulp_container.app.models import ContainerDistribution, ContainerNamespace

    distribution = (
        ContainerDistribution.objects.select_related("namespace")
        .filter(base_path=base_path, pulp_domain=domain)
        .first()
    )
    if distribution is not None:
        if user.has_perm(DISTRIBUTION_PULL_PERMISSION, distribution):
            return True
        namespace = distribution.namespace
    else:
        namespace = ContainerNamespace.objects.filter(name=base_path.split("/")[0], pulp_domain=domain).first()
    return namespace is not None and user.has_perm(NAMESPACE_PULL_PERMISSION, namespace)


def readable_distributions(user, queryset):
    """Restrict a ContainerDistribution queryset to what ``can_read_repository`` allows."""
    if _reads_everything(user):
        return queryset

    from pulp_container.app.models import ContainerDistribution, ContainerNamespace

    distributions = ContainerDistribution.objects.all()
    readable = get_objects_for_user(user, DOMAIN_READ_PERMISSIONS, distributions, any_perm=True)
    namespaces = get_objects_for_user(user, NAMESPACE_PULL_PERMISSION, ContainerNamespace.objects.all())
    return queryset.filter(
        Q(pulp_domain__name__startswith=PUBLIC_DOMAIN_PREFIX)
        | Q(pulp_domain__name__in=_readonly_group_domains(user))
        | Q(pk__in=readable.values("pk"))
        | Q(namespace__in=namespaces.values("pk"))
    )


class DomainRegistryPermission(BasePermission):
    """
    Require an authenticated user and check every requested scope.

    A read of ``<domain>/<path>`` is checked with ``can_read_repository``. A push is checked with
    ``PermissionChecker.has_push_permissions``, which covers pushing to an existing distribution,
    creating one in an existing namespace and creating a namespace. A cross-repository blob mount
    also needs read access to the source repository. The catalog scope is allowed here and
    filtered by ``readable_distributions``.
    """

    message = "Access to the requested resource is not authorized."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser:
            return True

        from pulp_container.app.authorization import PermissionChecker
        from pulp_container.app.token_verification import get_scopes

        scopes = get_scopes(request)
        if not scopes:
            return False

        checker = PermissionChecker(user)
        for scope in scopes:
            if not self._scope_permitted(user, checker, scope):
                _logger.info("Registry %s denied for user=%s on %s", scope.action, user.username, scope.name)
                return False
        return True

    @staticmethod
    def _scope_permitted(user, checker, scope):
        if scope.resource_type == "registry":
            return scope.name == "catalog"
        if scope.resource_type != "repository":
            return False
        if scope.action == "push":
            return checker.has_push_permissions(scope.name)
        if scope.action == "pull":
            return can_read_repository(user, scope.name)
        return False


# The upstream attributes, kept so token-auth deployments keep pulp_container's behaviour.
_upstream = {}


def _authentication_classes(self):
    if _token_auth_disabled():
        return api_settings.DEFAULT_AUTHENTICATION_CLASSES
    return _upstream["authentication_classes"].fget(self)


def _permission_classes(self):
    if _token_auth_disabled():
        return [DomainRegistryPermission]
    return _upstream["permission_classes"].fget(self)


def _catalog_queryset(self, *args, **kwargs):
    queryset = _upstream["catalog_get_queryset"](self, *args, **kwargs)
    if _token_auth_disabled():
        return readable_distributions(self.request.user, queryset)
    return queryset


def apply_registry_overrides():
    """Idempotent: safe to call once per process at plugin startup."""
    from pulp_container.app.registry_api import CatalogView, ContainerRegistryApiMixin

    for name in ("authentication_classes", "permission_classes"):
        _upstream.setdefault(name, ContainerRegistryApiMixin.__dict__[name])
    _upstream.setdefault("catalog_get_queryset", CatalogView.__dict__["get_queryset"])

    ContainerRegistryApiMixin.authentication_classes = property(_authentication_classes)
    ContainerRegistryApiMixin.permission_classes = property(_permission_classes)
    CatalogView.get_queryset = _catalog_queryset
    _logger.debug("pulp_service replaced the registry authentication, permissions and catalog queryset")
