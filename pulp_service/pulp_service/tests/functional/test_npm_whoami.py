"""
Functional tests for the npm ``/-/whoami`` endpoint served by the content app.

The content app is authorised by a content guard reading the ``X-RH-IDENTITY`` header that nsgw
injects after authenticating the caller, and DRF authentication never resolves that header into a
user, so the caller's identity is reported by ``pulp_service.app.content.npm_whoami_username``
through pulp_npm's ``NPM_WHOAMI_USERNAME_RESOLVER`` setting (set in ``dev-container/settings.py``).

A service domain with a name outside the ``public-`` prefix gets a default identity content guard,
which the distribution inherits; a ``public-`` domain does not, so those distributions reach the
resolver without a guard in front of it. Both cases are covered below.

The tests skip themselves until the installed pulp_npm serves the endpoint from the content app.
"""

import json
from base64 import b64encode
from pathlib import Path
from urllib.parse import urljoin
from uuid import uuid4

import pytest
import requests

import pulp_npm

_HAS_CONTENT_ROUTE = (Path(pulp_npm.__file__).parent / "app" / "content.py").is_file()

pytestmark = pytest.mark.skipif(
    not _HAS_CONTENT_ROUTE,
    reason="the installed pulp_npm does not serve /-/whoami from the content app",
)

ORG_ID = "123456789"


def _identity_header(org_id, username):
    identity = {
        "identity": {
            "org_id": org_id,
            "internal": {"org_id": org_id},
            "user": {"username": username},
        }
    }
    return b64encode(json.dumps(identity).encode()).decode()


def _x509_identity_header(subject_dn):
    identity = {"identity": {"x509": {"subject_dn": subject_dn}}}
    return b64encode(json.dumps(identity).encode()).decode()


@pytest.fixture
def npm_whoami_url(anonymous_user, add_to_cleanup, create_service_domain, npm_bindings, monitor_task):
    """Create an npm distribution in its own domain and return the URL clients probe."""
    owner_header = _identity_header(ORG_ID, "whoami-owner")

    def _create(public=False):
        """Create a distribution; ``public=True`` uses a domain without a default guard."""
        domain = create_service_domain(f"public-{uuid4()}" if public else None, identity_header=owner_header)
        api_client = npm_bindings.DistributionsNpmApi.api_client
        # Create as the owner identity, then poll the task as the admin: the task poller uses its
        # own client, which is anonymous inside the ``anonymous_user`` context.
        with anonymous_user:
            api_client.default_headers["x-rh-identity"] = owner_header
            try:
                response = npm_bindings.DistributionsNpmApi.create(
                    {"name": str(uuid4()), "base_path": str(uuid4())},
                    pulp_domain=domain.name,
                )
            finally:
                api_client.default_headers.pop("x-rh-identity", None)

        distribution_href = monitor_task(response.task).created_resources[0]
        add_to_cleanup(npm_bindings.DistributionsNpmApi, distribution_href)
        distribution = npm_bindings.DistributionsNpmApi.read(distribution_href)

        return urljoin(distribution.base_url, "-/whoami")

    return _create


def test_reports_the_identity_of_the_caller(npm_whoami_url):
    """A registry identity is reported as "<org_id>|<username>" and is never cached."""
    headers = {"x-rh-identity": _identity_header(ORG_ID, "whoami-user")}

    response = requests.get(npm_whoami_url(), headers=headers, timeout=30)

    assert response.status_code == 200, response.text
    assert response.json() == {"username": f"{ORG_ID}|whoami-user"}
    assert "no-store" in response.headers.get("Cache-Control", "")
    assert "Authorization" in response.headers.get("Vary", "")


def test_challenges_an_anonymous_caller(npm_whoami_url):
    """An anonymous request is challenged, so a client knows to present credentials."""
    response = requests.get(npm_whoami_url(), timeout=30)

    assert response.status_code == 401, response.text
    assert response.headers.get("WWW-Authenticate", "").lower().startswith("basic ")
    assert "no-store" in response.headers.get("Cache-Control", "")


def test_reports_nothing_for_an_entitlement_certificate(npm_whoami_url):
    """An x509 subject DN is not a username, so the request stays unidentified."""
    headers = {"x-rh-identity": _x509_identity_header("CN=service-account,O=Red Hat")}

    response = requests.get(npm_whoami_url(), headers=headers, timeout=30)

    assert response.status_code == 401, response.text
    assert response.headers.get("WWW-Authenticate", "").lower().startswith("basic ")


def test_reports_nothing_for_a_malformed_identity(npm_whoami_url):
    """An identity the resolver cannot read fails closed instead of answering."""
    response = requests.get(npm_whoami_url(public=True), headers={"x-rh-identity": "not-base64"}, timeout=30)

    assert response.status_code == 401, response.text


def test_does_not_share_an_answer_between_callers(npm_whoami_url):
    """Two identities probing the same URL each see their own username."""
    url = npm_whoami_url()

    first = requests.get(url, headers={"x-rh-identity": _identity_header(ORG_ID, "first-user")}, timeout=30)
    second = requests.get(url, headers={"x-rh-identity": _identity_header(ORG_ID, "second-user")}, timeout=30)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == {"username": f"{ORG_ID}|first-user"}
    assert second.json() == {"username": f"{ORG_ID}|second-user"}
