"""
Unit tests for the npm ``/-/whoami`` identity resolver used by the content app.

The content app is authorised by a content guard reading the ``X-RH-IDENTITY`` header that nsgw
injects, so DRF never populates ``request["user"]``. The resolver reports the same identity the
guard trusts, without touching the database.
"""

import json
from base64 import b64encode
from unittest.mock import MagicMock

import pytest
from django.test import override_settings

from pulp_service.app.content import npm_whoami_username


def _encode_identity(identity_dict):
    return b64encode(json.dumps(identity_dict).encode()).decode()


def _make_request(identity=None, raw_identity=None):
    request = MagicMock()
    headers = {}
    if raw_identity is not None:
        headers["x-rh-identity"] = raw_identity
    elif identity is not None:
        headers["x-rh-identity"] = _encode_identity(identity)
    request.headers = headers
    return request


STANDARD_IDENTITY = {"identity": {"org_id": "1979710", "user": {"username": "testuser"}}}
SERVICE_ACCOUNT_IDENTITY = {"identity": {"org_id": "1979710", "service_account": {"username": "service-account-1"}}}
REGISTRY_IDENTITY = {
    "identity": {
        "type": "Registry",
        "auth_type": "registry-auth",
        "registry": {"org_id": "11009103", "username": "service-account"},
    }
}
X509_IDENTITY = {"identity": {"x509": {"subject_dn": "CN=service-account,O=Red Hat"}}}


class TestNpmWhoamiUsername:
    """Unit tests for the npm whoami identity resolver."""

    def test_reports_a_standard_identity(self):
        assert npm_whoami_username(_make_request(STANDARD_IDENTITY)) == "1979710|testuser"

    def test_reports_a_registry_identity(self):
        assert npm_whoami_username(_make_request(REGISTRY_IDENTITY)) == "11009103|service-account"

    @override_settings(AUTHENTICATION_JSON_HEADER_JQ_FILTER=".identity.service_account.username")
    def test_reports_a_service_account_identity(self):
        """A service account token resolves to a bare username, as it does for the REST API."""
        assert npm_whoami_username(_make_request(SERVICE_ACCOUNT_IDENTITY)) == "service-account-1"

    def test_reports_nothing_for_an_entitlement_certificate(self):
        """An x509 subject DN is not a username, so the caller stays unidentified."""
        assert npm_whoami_username(_make_request(X509_IDENTITY)) is None

    def test_reports_nothing_without_the_header(self):
        assert npm_whoami_username(_make_request()) is None

    def test_reports_nothing_for_an_unparsable_header(self):
        request = _make_request(raw_identity="not-base64-json")
        assert npm_whoami_username(request) is None

    @pytest.mark.parametrize(
        "identity",
        [
            {},
            {"identity": {}},
            {"identity": {"user": {}}},
            {"identity": {"org_id": "1979710", "user": {"username": ""}}},
            {"identity": {"org_id": "1979710", "user": {"username": "   "}}},
            {"identity": {"type": "Registry", "auth_type": "registry-auth", "registry": {}}},
        ],
    )
    def test_reports_nothing_for_an_incomplete_identity(self, identity):
        assert npm_whoami_username(_make_request(identity)) is None
