"""Authenticate and authorize the container registry (``/v2/``) like the rest of pulp-service.

With ``TOKEN_AUTH_DISABLED``, pulp_container authenticates every registry view with
``RegistryAuthentication`` (local Basic auth only) and authorizes with ``RegistryPermission``
(anyone may read, only superusers may write). The gateway identity in ``X-RH-IDENTITY`` is never
read on ``/v2/``, so customers cannot push to the domains they administer.

This module overrides ``ContainerRegistryApiMixin`` from ``PulpServicePluginAppConfig.ready()``:

* authentication uses ``DEFAULT_AUTHENTICATION_CLASSES``, so ``/v2/`` resolves the same
  ``org_id|username`` user (and ``rh-org-<org_id>`` group) as ``/api/pulp/``;
* writes are allowed for superusers and for users whose domain, namespace or distribution roles
  grant push, evaluated by pulp_container's own ``PermissionChecker``;
* reads are unchanged and stay open, matching ``RegistryPermission``.

With token auth enabled the upstream behaviour is left untouched.
"""

import logging

from django.conf import settings
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.settings import api_settings

from pulp_service.app.authentication import EmptyBasicCredentialsAuthentication

_logger = logging.getLogger(__name__)


def _token_auth_disabled():
    return settings.get("TOKEN_AUTH_DISABLED", False)


class DomainRegistryPermission(BasePermission):
    """
    Allow registry writes only when every requested scope is permitted.

    A push to ``<domain>/<path>`` is checked with ``PermissionChecker.has_push_permissions``,
    which covers pushing to an existing distribution, creating one in an existing namespace and
    creating a namespace. A cross-repository blob mount additionally requires pull access to the
    source repository, mirroring ``TokenPermission``.
    """

    message = "Access to the requested resource is not authorized."

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True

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
            if not self._scope_permitted(checker, scope):
                _logger.info("Registry %s denied for user=%s on %s", scope.action, user.username, scope.name)
                return False
        return True

    @staticmethod
    def _scope_permitted(checker, scope):
        if scope.resource_type != "repository":
            return False
        if scope.action == "push":
            return checker.has_push_permissions(scope.name)
        if scope.action == "pull":
            return checker.has_pull_permissions(scope.name)
        return False


# The upstream properties, kept so token-auth deployments keep pulp_container's behaviour.
_upstream = {}


def _authentication_classes(self):
    if _token_auth_disabled():
        return [EmptyBasicCredentialsAuthentication, *api_settings.DEFAULT_AUTHENTICATION_CLASSES]
    return _upstream["authentication_classes"].fget(self)


def _permission_classes(self):
    if _token_auth_disabled():
        return [DomainRegistryPermission]
    return _upstream["permission_classes"].fget(self)


def apply_registry_overrides():
    """Idempotent: safe to call once per process at plugin startup."""
    from pulp_container.app.registry_api import ContainerRegistryApiMixin

    for name in ("authentication_classes", "permission_classes"):
        _upstream.setdefault(name, ContainerRegistryApiMixin.__dict__[name])

    ContainerRegistryApiMixin.authentication_classes = property(_authentication_classes)
    ContainerRegistryApiMixin.permission_classes = property(_permission_classes)
    _logger.debug("pulp_service replaced ContainerRegistryApiMixin authentication and permission classes")
