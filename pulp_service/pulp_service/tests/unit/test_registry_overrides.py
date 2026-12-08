"""
Tests for the container registry (``/v2/``) authentication and authorization override.

The requests go through the real pulp_container URLs and views, so they cover the installed
override, pulp_container's ``PermissionChecker`` and the container access policies together.
"""

import json
from base64 import b64encode
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from rest_framework.settings import api_settings

from pulpcore.app.util import set_current_user, set_domain
from pulpcore.plugin.models import Domain, Group
from pulpcore.plugin.util import assign_role

from pulp_container.app.registry_api import BlobUploads
from pulp_container.app.token_verification import RegistryPermission, TokenAuthentication, TokenPermission

from pulp_service.app import registry_overrides
from pulp_service.app.authentication import RHTermsBasedRegistryAuthentication
from pulp_service.app.constants import ORG_GROUP_PREFIX
from pulp_service.app.registry_overrides import DomainRegistryPermission

pytestmark = pytest.mark.django_db

User = get_user_model()


def _domain(name):
    """``objects.create`` skips ``full_clean``, so only the storage fields need valid values."""
    return Domain.objects.create(
        name=name,
        storage_class="pulpcore.app.models.storage.FileSystem",
        storage_settings={"MEDIA_ROOT": "/var/lib/pulp/media/", "location": "/var/lib/pulp/media/"},
    )


def _identity(org_id, username):
    identity = {
        "identity": {
            "org_id": org_id,
            "internal": {"org_id": org_id},
            "type": "User",
            "user": {"username": username},
        }
    }
    return b64encode(json.dumps(identity).encode()).decode()


def _user(org_id, username, **fields):
    """The user RHTermsBasedRegistryAuthentication resolves for this identity."""
    return User.objects.create(username=f"{org_id}|{username}", **fields)


def _start_upload(domain, repo, identity=None, authorization=None, query=""):
    headers = {}
    if identity:
        headers["HTTP_X_RH_IDENTITY"] = identity
    if authorization:
        headers["HTTP_AUTHORIZATION"] = authorization
    return Client().post(f"/v2/{domain.name}/{repo}/blobs/uploads/{query}", **headers)


def _error_code(response):
    return response.json()["errors"][0]["code"]


@pytest.fixture(autouse=True)
def _reset_request_context():
    """Requests leave the current user and domain in ContextVars of the test thread.

    A stale user would receive the creator roles of the next test's domains, after the
    transaction that created that user has been rolled back.
    """
    set_current_user(None)
    set_domain(None)
    yield
    set_current_user(None)
    set_domain(None)


@pytest.fixture
def domains():
    suffix = uuid4().hex[:8]
    return _domain(f"registry-own-{suffix}"), _domain(f"registry-other-{suffix}")


@pytest.fixture
def org_id():
    return str(uuid4().int)[:8]


class TestOverrideInstalled:
    def test_permission_class_is_overridden(self):
        assert BlobUploads().permission_classes == [DomainRegistryPermission]

    def test_authentication_uses_default_classes(self):
        classes = BlobUploads().authentication_classes

        assert list(classes) == list(api_settings.DEFAULT_AUTHENTICATION_CLASSES)
        assert RHTermsBasedRegistryAuthentication in classes

    def test_override_is_idempotent(self):
        registry_overrides.apply_registry_overrides()

        assert BlobUploads().permission_classes == [DomainRegistryPermission]

    @override_settings(TOKEN_AUTH_DISABLED=False)
    def test_token_auth_keeps_upstream_behaviour(self):
        view = BlobUploads()

        assert view.permission_classes == [TokenPermission]
        assert view.authentication_classes == [TokenAuthentication]

    def test_upstream_properties_are_kept(self):
        assert registry_overrides._upstream["permission_classes"].fget(BlobUploads()) == [RegistryPermission]


class TestPush:
    def test_domain_admin_can_push_to_own_domain(self, domains, org_id):
        own, _ = domains
        user = _user(org_id, "admin")
        assign_role("service.domain_admin", user, domain=own)

        response = _start_upload(own, "team/app", identity=_identity(org_id, "admin"))

        assert response.status_code == 202, response.content

    def test_domain_admin_cannot_push_to_other_domain(self, domains, org_id):
        own, other = domains
        user = _user(org_id, "admin")
        assign_role("service.domain_admin", user, domain=own)

        response = _start_upload(other, "team/app", identity=_identity(org_id, "admin"))

        assert response.status_code == 403
        assert _error_code(response) == "DENIED"

    def test_domain_viewer_cannot_push(self, domains, org_id):
        own, _ = domains
        user = _user(org_id, "viewer")
        assign_role("service.domain_viewer", user, domain=own)

        response = _start_upload(own, "team/app", identity=_identity(org_id, "viewer"))

        assert response.status_code == 403
        assert _error_code(response) == "DENIED"

    def test_org_group_role_grants_push(self, domains, org_id):
        own, _ = domains
        _user(org_id, "member")
        group = Group.objects.create(name=f"{ORG_GROUP_PREFIX}{org_id}")
        assign_role("service.domain_admin", group, domain=own)

        response = _start_upload(own, "app", identity=_identity(org_id, "member"))

        assert response.status_code == 202, response.content

    def test_superuser_can_push_anywhere(self, domains, org_id):
        _, other = domains
        _user(org_id, "root", is_superuser=True)

        response = _start_upload(other, "app", identity=_identity(org_id, "root"))

        assert response.status_code == 202, response.content

    def test_mount_requires_pull_on_source(self, domains, org_id):
        own, other = domains
        user = _user(org_id, "admin")
        assign_role("service.domain_admin", user, domain=own)

        response = _start_upload(
            own,
            "app",
            identity=_identity(org_id, "admin"),
            query=f"?from={other.name}/app&mount=sha256:{'0' * 64}",
        )

        assert response.status_code == 403
        assert _error_code(response) == "DENIED"


class TestAuthentication:
    def test_missing_identity_is_challenged(self, domains):
        own, _ = domains

        response = _start_upload(own, "app")

        assert response.status_code == 401
        assert response["WWW-Authenticate"].startswith("Basic realm=")

    def test_empty_basic_credentials_are_challenged(self, domains):
        own, _ = domains

        response = _start_upload(own, "app", authorization="Basic Og==")

        assert response.status_code == 401
        assert response["WWW-Authenticate"].startswith("Basic realm=")

    def test_identity_header_assigns_org_group(self, domains, org_id):
        own, _ = domains
        user = _user(org_id, "member")

        _start_upload(own, "app", identity=_identity(org_id, "member"))

        assert user.groups.filter(name=f"{ORG_GROUP_PREFIX}{org_id}").exists()


class TestReads:
    @pytest.mark.parametrize("authorization", [None, "Basic Og=="])
    def test_anonymous_read_is_challenged(self, domains, authorization):
        own, _ = domains
        headers = {"HTTP_AUTHORIZATION": authorization} if authorization else {}

        response = Client().get(f"/v2/{own.name}/missing/tags/list", **headers)

        assert response.status_code == 401
        assert response["WWW-Authenticate"].startswith("Basic realm=")

    def test_authenticated_read_is_allowed(self, domains, org_id):
        own, _ = domains
        user = _user(org_id, "viewer")
        assign_role("service.domain_viewer", user, domain=own)

        response = Client().get(f"/v2/{own.name}/missing/tags/list", HTTP_X_RH_IDENTITY=_identity(org_id, "viewer"))

        assert response.status_code == 404
