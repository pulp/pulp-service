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

from pulp_container.app.models import ContainerDistribution, ContainerNamespace
from pulp_container.app.registry_api import BlobUploads, CatalogView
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


def _list_tags(domain, repo, identity):
    return Client().get(f"/v2/{domain.name}/{repo}/tags/list", HTTP_X_RH_IDENTITY=identity)


def _distribution(domain, base_path):
    """A distribution as a push creates it: private=False, in a namespace named after the first segment."""
    namespace, _ = ContainerNamespace.objects.get_or_create(name=base_path.split("/")[0], pulp_domain=domain)
    return ContainerDistribution.objects.create(
        name=f"{domain.name}-{base_path}", base_path=base_path, namespace=namespace, pulp_domain=domain
    )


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

    def test_catalog_queryset_is_overridden(self):
        assert CatalogView.get_queryset is registry_overrides._catalog_queryset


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

    @pytest.mark.parametrize("role", ["service.domain_viewer", "service.domain_admin"])
    def test_domain_member_can_read_own_domain(self, domains, org_id, role):
        own, _ = domains
        assign_role(role, _user(org_id, "member"), domain=own)

        response = _list_tags(own, "missing", _identity(org_id, "member"))

        assert response.status_code == 404

    def test_domain_member_cannot_read_other_domain(self, domains, org_id):
        own, other = domains
        assign_role("service.domain_admin", _user(org_id, "member"), domain=own)

        response = _list_tags(other, "missing", _identity(org_id, "member"))

        assert response.status_code == 403
        assert _error_code(response) == "DENIED"

    def test_non_private_distribution_is_not_readable_by_outsiders(self, domains, org_id):
        """Pushed distributions default to private=False; that must not open them to other tenants."""
        _, other = domains
        _distribution(other, "team/app")
        _user(org_id, "outsider")

        response = _list_tags(other, "team/app", _identity(org_id, "outsider"))

        assert response.status_code == 403

    def test_org_group_role_grants_read(self, domains, org_id):
        own, _ = domains
        _user(org_id, "member")
        group = Group.objects.create(name=f"{ORG_GROUP_PREFIX}{org_id}")
        assign_role("service.domain_viewer", group, domain=own)

        response = _list_tags(own, "missing", _identity(org_id, "member"))

        assert response.status_code == 404

    def test_distribution_role_grants_read(self, domains, org_id):
        _, other = domains
        distribution = _distribution(other, "team/app")
        user = _user(org_id, "collaborator")
        assign_role("container.containerdistribution_consumer", user, obj=distribution)

        assert registry_overrides.can_read_repository(user, f"{other.name}/team/app")
        assert not registry_overrides.can_read_repository(user, f"{other.name}/team/other")

    def test_namespace_role_grants_read(self, domains, org_id):
        _, other = domains
        distribution = _distribution(other, "team/app")
        user = _user(org_id, "collaborator")
        assign_role("container.containernamespace_consumer", user, obj=distribution.namespace)

        assert registry_overrides.can_read_repository(user, f"{other.name}/team/app")
        assert registry_overrides.can_read_repository(user, f"{other.name}/team/not-pushed-yet")
        assert not registry_overrides.can_read_repository(user, f"{other.name}/elsewhere/app")

    def test_public_domain_is_readable_by_any_user(self, org_id):
        public = _domain(f"public-registry-{uuid4().hex[:8]}")
        _user(org_id, "outsider")

        response = _list_tags(public, "missing", _identity(org_id, "outsider"))

        assert response.status_code == 404

    def test_admin_readonly_reads_every_domain(self, domains, org_id):
        _, other = domains
        user = _user(org_id, "support")
        user.groups.add(Group.objects.create(name=f"admin-readonly-{uuid4().hex[:8]}"))

        with override_settings(ADMIN_READONLY_GROUP=user.groups.get().name):
            response = _list_tags(other, "missing", _identity(org_id, "support"))

        assert response.status_code == 404

    def test_domain_policy_readonly_group_reads_its_domain(self, domains, org_id):
        own, other = domains
        user = _user(org_id, "partner")
        group = Group.objects.create(name=f"readonly-{uuid4().hex[:8]}")
        user.groups.add(group)

        with override_settings(DOMAIN_ACCESS_POLICIES={other.name: {"readonly_group": group.name}}):
            assert registry_overrides.can_read_repository(user, f"{other.name}/app")
            assert not registry_overrides.can_read_repository(user, f"{own.name}/app")

    def test_mount_from_readable_repository_is_permitted(self, domains, org_id):
        own, _ = domains
        assign_role("service.domain_admin", _user(org_id, "admin"), domain=own)

        response = _start_upload(
            own,
            "app",
            identity=_identity(org_id, "admin"),
            query=f"?from={own.name}/missing&mount=sha256:{'0' * 64}",
        )

        assert response.status_code == 404


class TestCatalog:
    def test_catalog_lists_only_readable_repositories(self, domains, org_id):
        own, other = domains
        public = _domain(f"public-registry-{uuid4().hex[:8]}")
        for domain in (own, other, public):
            _distribution(domain, "team/app")
        assign_role("service.domain_viewer", _user(org_id, "member"), domain=own)

        response = Client().get("/v2/_catalog?n=1000", HTTP_X_RH_IDENTITY=_identity(org_id, "member"))

        assert response.status_code == 200, response.content
        repositories = set(response.json()["repositories"])
        assert f"{own.name}/team/app" in repositories
        assert f"{public.name}/team/app" in repositories
        assert f"{other.name}/team/app" not in repositories

    def test_catalog_requires_authentication(self):
        response = Client().get("/v2/_catalog")

        assert response.status_code == 401

    def test_superuser_catalog_lists_everything(self, domains, org_id):
        own, other = domains
        for domain in (own, other):
            _distribution(domain, "team/app")
        _user(org_id, "root", is_superuser=True)

        response = Client().get("/v2/_catalog?n=1000", HTTP_X_RH_IDENTITY=_identity(org_id, "root"))

        repositories = set(response.json()["repositories"])
        assert {f"{own.name}/team/app", f"{other.name}/team/app"} <= repositories
