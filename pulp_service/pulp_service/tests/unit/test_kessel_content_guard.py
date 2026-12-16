"""
Unit tests for KesselContentGuard.permit(): identity parsing and fail-closed behavior.

The Kessel client (check_permission) is mocked; its own behavior is covered in test_kessel_client.py.
"""

import json
import logging
from base64 import b64encode
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from pulp_service.app.models import KesselContentGuard
from pulp_service.exceptions import AuthenticationError

PERMISSION = "content_sources_repository_view"
_CHECK = "pulp_service.app.models.check_permission"


def _guard():
    # pulp_domain must be explicit: its default (get_domain_pk) queries the DB.
    return KesselContentGuard(name="test", permission=PERMISSION, pulp_domain=None)


def _request(identity):
    header = b64encode(json.dumps({"identity": identity}).encode()).decode()
    return SimpleNamespace(headers={"x-rh-identity": header})


USER = {"type": "User", "org_id": "org1", "user": {"user_id": "u1"}}


def test_user_allowed():
    with patch(_CHECK, return_value=True) as check:
        assert _guard().permit(_request(USER)) is None
    check.assert_called_once_with("org1", "u1", PERMISSION)


def test_service_account_uses_service_account_user_id():
    identity = {"type": "ServiceAccount", "org_id": "org1", "service_account": {"user_id": "sa1"}}
    with patch(_CHECK, return_value=True) as check:
        _guard().permit(_request(identity))
    check.assert_called_once_with("org1", "sa1", PERMISSION)


def test_service_access_token_identity_uses_token_sub():
    # Exact identity the packages gateway sends for service access tokens: auth_type is
    # registry-auth (not jwt-auth) and service_account.user_id is the token's sub.
    identity = {
        "auth_type": "registry-auth",
        "internal": {"auth_time": 0, "cross_access": False, "org_id": "321"},
        "org_id": "321",
        "type": "ServiceAccount",
        "service_account": {"username": "service-account-123-456", "client_id": "789", "user_id": "000"},
    }
    with patch(_CHECK, return_value=True) as check:
        assert _guard().permit(_request(identity)) is None
    check.assert_called_once_with("321", "000", PERMISSION)


def test_internal_org_id_fallback():
    identity = {"type": "User", "internal": {"org_id": "org2"}, "user": {"user_id": "u1"}}
    with patch(_CHECK, return_value=True) as check:
        _guard().permit(_request(identity))
    check.assert_called_once_with("org2", "u1", PERMISSION)


def test_denied_raises_permission_error():
    with patch(_CHECK, return_value=False), pytest.raises(PermissionError):
        _guard().permit(_request(USER))


def test_missing_header_raises_authentication_error():
    with patch(_CHECK) as check, pytest.raises(AuthenticationError):
        _guard().permit(SimpleNamespace(headers={}))
    check.assert_not_called()


@pytest.mark.parametrize(
    "header",
    [
        "not-base64!!",
        b64encode(b"not json").decode(),
        b64encode(json.dumps(["not", "a", "dict"]).encode()).decode(),
        b64encode(json.dumps({"identity": {"type": "System", "org_id": "org1"}}).encode()).decode(),
        b64encode(json.dumps({"identity": {"type": "User", "user": {"user_id": "u1"}}}).encode()).decode(),
        b64encode(json.dumps({"identity": {"type": "User", "org_id": "org1", "user": {}}}).encode()).decode(),
    ],
    ids=["non-base64", "non-json", "non-dict", "system-type", "missing-org-id", "missing-user-id"],
)
def test_bad_header_raises_permission_error(header):
    with patch(_CHECK) as check, pytest.raises(PermissionError):
        _guard().permit(SimpleNamespace(headers={"x-rh-identity": header}))
    check.assert_not_called()


def test_kessel_error_fails_closed():
    with patch(_CHECK, side_effect=RuntimeError("kessel down")), pytest.raises(PermissionError):
        _guard().permit(_request(USER))


def test_deeply_nested_identity_denied():
    header = b64encode(b"[" * 100000).decode()
    with pytest.raises(PermissionError):
        _guard().permit(SimpleNamespace(headers={"x-rh-identity": header}))


def test_kessel_error_not_logged_again_by_guard(caplog):
    # check_permission owns the error log (it knows the step and workspace); permit() only translates.
    with patch(_CHECK, side_effect=RuntimeError("")), pytest.raises(PermissionError):
        _guard().permit(_request(USER))

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize(
    ("header", "type_name"),
    [
        ("not-base64!!", "Error"),
        (b64encode(b"not json").decode(), "JSONDecodeError"),
        (b64encode(json.dumps({"identity": {"type": "System", "org_id": "org1"}}).encode()).decode(), "System"),
        (b64encode(json.dumps({"identity": {"type": "User", "user": {"user_id": "u1"}}}).encode()).decode(), "User"),
    ],
    ids=["non-base64", "non-json", "system-type", "missing-org-id"],
)
def test_bad_header_logged_without_header_value(caplog, header, type_name):
    with caplog.at_level(logging.INFO, logger="pulp_service.app.models"), pytest.raises(PermissionError):
        _guard().permit(SimpleNamespace(headers={"x-rh-identity": header}))

    assert [r for r in caplog.records if r.levelno == logging.INFO and r.name == "pulp_service.app.models"]
    assert header not in caplog.text
    assert type_name in caplog.text


def test_forged_identity_type_logged_escaped(caplog):
    identity = {"type": "User\nKessel allowed fake", "user": {"user_id": "u1"}}
    with caplog.at_level(logging.INFO, logger="pulp_service.app.models"), pytest.raises(PermissionError):
        _guard().permit(_request(identity))

    assert all("\n" not in r.getMessage() for r in caplog.records)


def test_missing_header_not_logged(caplog):
    with caplog.at_level(logging.INFO), pytest.raises(AuthenticationError):
        _guard().permit(SimpleNamespace(headers={}))

    assert not [r for r in caplog.records if r.levelno >= logging.INFO]
