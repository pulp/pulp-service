"""
Functional tests validating the orphan-content RBAC scenario: once the
default permission class is switched to ``PulpServiceAccessPolicy``, a user who
uploads content into their domain must still be able to *view* that content even
though it is not in any repository (orphan content).

Under the previous (pre-RBAC) authorization this worked because content
reads were not repository-scoped. Under naive RBAC, pulpcore's
``BaseContentViewSet.scope_queryset`` scopes content reads by repository
membership, which hides orphan content and breaks read-after-upload.
``PulpServiceAccessPolicy`` (settings-driven, see ``ACCESS_POLICIES``) restores
visibility by gating content ``list`` on the domain-scoped ``core.view_content``
permission and dropping queryset scoping.

Setup mirrors the production self-service flow: the org creates its domain through
pulp-service's ``create-domain`` endpoint (``x-rh-identity``), which assigns
the ``service.domain_admin`` role -- including ``core.view_content`` -- to the
org's ``rh-org-<org_id>`` group. Orphan content is then uploaded (no repository)
by the admin superuser, and the reads under test are performed as the org.
"""

import contextlib
import json
import os
import tempfile
from base64 import b64encode
from types import SimpleNamespace
from urllib.parse import urljoin
from uuid import uuid4

import pytest
import requests

DOMAIN_OWNER_ORG_ID = "545454545"
UNRELATED_ORG_ID = "989898989"

# How many times list_orphan() retries a listing that missed the orphan because a
# concurrent suite's delete_orphans_pre sweep deleted it mid-test; see
# domain_with_orphan_content.
_SWEEP_RETRIES = 3


def _identity_header(org_id, username):
    identity = {
        "identity": {
            "org_id": org_id,
            "internal": {"org_id": org_id},
            "user": {"username": username},
        }
    }
    return b64encode(json.dumps(identity).encode()).decode()


def _upload_orphan(file_bindings, monitor_task, domain_name):
    """Upload one orphan file content unit (no repository) into the domain as the
    admin superuser and return its href."""
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as tf:
        tf.write(b"orphan content payload " + uuid4().hex.encode())
        tf_path = tf.name
    try:
        task = file_bindings.ContentFilesApi.create(
            relative_path=f"orphan-{uuid4().hex[:8]}.txt",
            file=tf_path,
            pulp_domain=domain_name,
        ).task
        return monitor_task(task).created_resources[0]
    finally:
        os.unlink(tf_path)


@pytest.fixture
def domain_with_orphan_content(
    template_domain_s3,  # noqa: ARG001
    pulpcore_bindings,
    file_bindings,
    bindings_cfg,
    monitor_task,
):
    """Create a domain owned by DOMAIN_OWNER_ORG_ID with one orphan file content unit.

    The domain is created via the self-service ``create-domain`` endpoint so the
    owning org receives ``core.view_content`` (through ``service.domain_admin``).

    Yields a probe namespace with ``owner_header``, ``orphan_href`` (the current
    unit's href), ``generic_content_url``, ``file_content_url`` and two helpers,
    ``ensure_orphan()`` and ``list_orphan(url, headers)``. The helpers exist because
    the CI pipeline runs every functional suite in parallel against one shared
    deployment, and the rpm suites dispatch pulpcore's ``delete_orphans_pre`` with
    ``orphan_protection_time=0``, which sweeps any content unit not in a repository
    version -- including this module's orphan, whose unanchored state is exactly what
    is under test and therefore cannot be protected by anchoring it in a repository
    version. When a sweep deletes the unit mid-test, ``ensure_orphan`` re-uploads a
    fresh one and ``list_orphan`` retries the listing, so a test only fails on a
    genuine visibility bug (or a sweep that outpaces every retry).
    """
    owner_header = _identity_header(DOMAIN_OWNER_ORG_ID, f"orphan-owner-{uuid4().hex[:8]}")
    domain_name = f"orphan-{uuid4().hex[:12]}"

    create_resp = requests.post(
        urljoin(bindings_cfg.host, "/api/pulp/create-domain/"),
        headers={"x-rh-identity": owner_header, "Content-Type": "application/json"},
        data=json.dumps({"name": domain_name}),
        timeout=60,
    )
    assert create_resp.status_code == 201, create_resp.text
    domain_href = create_resp.json()["pulp_href"]

    probe = SimpleNamespace(
        orphan_href=_upload_orphan(file_bindings, monitor_task, domain_name),
        owner_header=owner_header,
    )

    def _ensure_orphan():
        """Return the current unit's href, re-uploading if a sweep deleted it.

        Reading the unit as the admin superuser (the bindings' default auth) tells a
        concurrent sweep (404) apart from a visibility bug (the unit still exists);
        any error other than 404 propagates.
        """
        try:
            file_bindings.ContentFilesApi.read(probe.orphan_href)
        except file_bindings.ApiException as exc:
            if exc.status != 404:
                raise
            probe.orphan_href = _upload_orphan(file_bindings, monitor_task, domain_name)
        return probe.orphan_href

    def _list_orphan(url, headers):
        """GET the listing at ``url`` and require the orphan to appear in it."""
        for _ in range(_SWEEP_RETRIES):
            _ensure_orphan()
            response = requests.get(url, headers=headers, timeout=60)
            assert response.status_code == 200, response.text
            hrefs = [result["pulp_href"] for result in response.json()["results"]]
            if probe.orphan_href in hrefs:
                break
        else:
            pytest.fail(
                f"Orphan content unit {probe.orphan_href} did not appear in the listing after "
                f"{_SWEEP_RETRIES} attempts -- either it is not visible to this caller, or a "
                f"concurrent delete_orphans_pre sweep deleted every re-upload. Last listing: "
                f"{response.text[:500]}"
            )
        return response

    probe.ensure_orphan = _ensure_orphan
    probe.list_orphan = _list_orphan
    probe.generic_content_url = urljoin(bindings_cfg.host, f"/api/pulp/{domain_name}/api/v3/content/")
    probe.file_content_url = urljoin(bindings_cfg.host, f"/api/pulp/{domain_name}/api/v3/content/file/files/")

    yield probe

    with contextlib.suppress(Exception):
        monitor_task(pulpcore_bindings.DomainsApi.delete(domain_href).task)


def test_owner_org_views_orphan_content_via_generic_endpoint(domain_with_orphan_content):
    """The domain-owning org can GET orphan content via the generic /content/ endpoint."""
    probe = domain_with_orphan_content
    probe.list_orphan(probe.generic_content_url, headers={"x-rh-identity": probe.owner_header})


def test_owner_org_views_orphan_content_via_typed_file_endpoint(domain_with_orphan_content):
    """The domain-owning org can GET orphan content via the typed file /content/file/files/ endpoint."""
    probe = domain_with_orphan_content
    probe.list_orphan(probe.file_content_url, headers={"x-rh-identity": probe.owner_header})


def test_unrelated_org_cannot_view_orphan_content(domain_with_orphan_content):
    """An org with no access to the domain cannot see its orphan content.

    RBAC either denies the endpoint (403) or returns 200 with the orphan content
    filtered out. Accept either shape. ensure_orphan() runs first so the absence
    assertion is checked against a unit that exists when the request is made.
    """
    probe = domain_with_orphan_content
    stranger_header = _identity_header(UNRELATED_ORG_ID, f"stranger-{uuid4().hex[:8]}")
    orphan_href = probe.ensure_orphan()

    response = requests.get(probe.generic_content_url, headers={"x-rh-identity": stranger_header}, timeout=60)

    if response.status_code == 200:
        hrefs = [result["pulp_href"] for result in response.json()["results"]]
        assert orphan_href not in hrefs
    else:
        assert response.status_code == 403
