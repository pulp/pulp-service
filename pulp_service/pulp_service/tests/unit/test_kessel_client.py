"""
Unit tests for the Kessel client (pulp_service.app.kessel).

The gRPC stub and the RBAC v2 workspace lookup are mocked, so no network is needed.
"""

import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.test import override_settings
from kessel.inventory.v1beta2.allowed_pb2 import ALLOWED_FALSE, ALLOWED_TRUE, ALLOWED_UNSPECIFIED
from kessel.inventory.v1beta2.check_response_pb2 import CheckResponse

from pulp_service.app import kessel

PERMISSION = "content_sources_repository_view"


@pytest.fixture(autouse=True)
def decision_cache():
    """In-memory stand-in for the Redis-backed decision cache, so no test reaches Redis."""
    store = {}
    with (
        patch.object(kessel.KesselContentGuardCache, "get", side_effect=lambda key, **_: store.get(key)),
        patch.object(
            kessel.KesselContentGuardCache, "set", side_effect=lambda key, value, **_: store.__setitem__(key, value)
        ),
        patch.object(kessel.KesselContentGuardCache, "delete", side_effect=lambda key, **_: store.pop(key, None)),
    ):
        yield store


@pytest.fixture
def stub():
    kessel._default_workspace_id.cache_clear()
    stub = MagicMock()
    with (
        patch.object(kessel, "_stub", return_value=stub),
        patch.object(kessel, "_credentials", return_value=MagicMock()),
    ):
        yield stub
    kessel._default_workspace_id.cache_clear()


@pytest.fixture
def fetch_workspace():
    with patch.object(kessel, "fetch_default_workspace", return_value=SimpleNamespace(id="ws-1")) as fetch:
        yield fetch


def test_allowed_true_grants(stub, fetch_workspace):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    assert kessel.check_permission("org1", "u1", PERMISSION) is True

    fetch_workspace.assert_called_once()
    assert fetch_workspace.call_args.args[1] == "org1"
    request = stub.Check.call_args.args[0]
    assert request.object.resource_type == "workspace"
    assert request.object.resource_id == "ws-1"
    assert request.object.reporter.type == "rbac"
    assert request.relation == PERMISSION
    assert request.subject.resource.resource_type == "principal"
    assert request.subject.resource.resource_id == "redhat/u1"
    assert request.subject.resource.reporter.type == "rbac"


@pytest.mark.usefixtures("fetch_workspace")
@pytest.mark.parametrize("allowed", [ALLOWED_FALSE, ALLOWED_UNSPECIFIED])
def test_allowed_false_and_unspecified_deny(stub, allowed):
    stub.Check.return_value = CheckResponse(allowed=allowed)

    assert kessel.check_permission("org1", "u1", PERMISSION) is False


def test_workspace_lookup_cached_per_org(stub, fetch_workspace):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    kessel.check_permission("org1", "u1", PERMISSION)
    kessel.check_permission("org1", "u2", PERMISSION)

    fetch_workspace.assert_called_once()


def test_workspace_lookup_failure_not_cached(stub, fetch_workspace):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)
    fetch_workspace.side_effect = [requests.HTTPError("boom"), SimpleNamespace(id="ws-1")]

    with pytest.raises(requests.HTTPError):
        kessel.check_permission("org1", "u1", PERMISSION)

    assert kessel.check_permission("org1", "u1", PERMISSION) is True
    assert fetch_workspace.call_count == 2


def test_token_fetch_has_timeout():
    """A hung SSO token endpoint must not block forever (the SDK passes no timeout itself)."""
    kessel._credentials.cache_clear()
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/json"
    response._content = b'{"access_token": "t", "token_type": "Bearer", "expires_in": 300}'

    def _send(_adapter, request, **_kwargs):
        response.request = request
        return response

    with (
        override_settings(
            KESSEL_CLIENT_ID="id",
            KESSEL_CLIENT_SECRET="secret",  # noqa: S106
            KESSEL_TOKEN_URL="https://sso.example/token",  # noqa: S106
        ),
        patch("requests.adapters.HTTPAdapter.send", autospec=True) as send,
    ):
        send.side_effect = _send
        assert kessel._credentials().get_token().access_token == "t"  # noqa: S105
    kessel._credentials.cache_clear()
    assert send.call_args.kwargs["timeout"] == kessel._TIMEOUT


def test_missing_credentials_raises():
    """No insecure fallback: without client credentials the check fails (and the guard denies)."""
    kessel._credentials.cache_clear()
    with override_settings(KESSEL_CLIENT_ID="", KESSEL_CLIENT_SECRET=""), pytest.raises(RuntimeError):
        kessel._credentials()
    kessel._credentials.cache_clear()


@pytest.mark.usefixtures("fetch_workspace")
@pytest.mark.parametrize(
    ("allowed", "name"), [(ALLOWED_FALSE, "ALLOWED_FALSE"), (ALLOWED_UNSPECIFIED, "ALLOWED_UNSPECIFIED")]
)
def test_denial_logged_at_info(stub, caplog, allowed, name):
    stub.Check.return_value = CheckResponse(allowed=allowed)

    with caplog.at_level(logging.INFO, logger="pulp_service.app.kessel"):
        kessel.check_permission("org1", "u1", PERMISSION)

    [record] = [r for r in caplog.records if r.levelno == logging.INFO]
    for expected in ("denied", "org1", "u1", PERMISSION, "ws-1", name):
        assert expected in record.getMessage()


@pytest.mark.usefixtures("fetch_workspace")
def test_allow_logged_at_debug_only(stub, caplog):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    with caplog.at_level(logging.DEBUG, logger="pulp_service.app.kessel"):
        kessel.check_permission("org1", "u1", PERMISSION)

    assert not [r for r in caplog.records if r.levelno >= logging.INFO]
    [record] = [r for r in caplog.records if r.levelno == logging.DEBUG and "ALLOWED_TRUE" in r.getMessage()]
    for expected in ("allowed", "ws-1"):
        assert expected in record.getMessage()


@pytest.mark.usefixtures("fetch_workspace")
def test_check_failure_logged_with_workspace(stub, caplog):
    stub.Check.side_effect = RuntimeError("unavailable")

    with pytest.raises(RuntimeError):
        kessel.check_permission("org1", "u1", PERMISSION)

    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    for expected in ("Kessel Check", "ws-1", "org1", "u1", PERMISSION, "RuntimeError"):
        assert expected in record.getMessage()


@pytest.mark.usefixtures("stub")
def test_workspace_lookup_failure_logged(caplog):
    with (
        patch.object(kessel, "fetch_default_workspace", side_effect=requests.HTTPError("403 Forbidden")),
        pytest.raises(requests.HTTPError),
    ):
        kessel.check_permission("org1", "u1", PERMISSION)

    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    for expected in ("RBAC workspace lookup", "org1", "u1", PERMISSION, "HTTPError", "403 Forbidden"):
        assert expected in record.getMessage()


@pytest.mark.usefixtures("fetch_workspace")
def test_identity_values_logged_escaped(stub, caplog):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_FALSE)

    with caplog.at_level(logging.INFO, logger="pulp_service.app.kessel"):
        kessel.check_permission("org1\nKessel allowed fake", "u1\nforged", PERMISSION)

    assert all("\n" not in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("fetch_workspace")
def test_cache_hit_skips_kessel(stub):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    assert kessel.check_permission("org1", "u1", PERMISSION) is True
    assert kessel.check_permission("org1", "u1", PERMISSION) is True
    assert stub.Check.call_count == 1


@pytest.mark.usefixtures("fetch_workspace")
def test_denial_cached(stub):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_FALSE)

    assert kessel.check_permission("org1", "u1", PERMISSION) is False
    assert kessel.check_permission("org1", "u1", PERMISSION) is False
    assert stub.Check.call_count == 1


@pytest.mark.usefixtures("fetch_workspace")
def test_cache_key_includes_permission(stub):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    kessel.check_permission("org1", "u1", PERMISSION)
    kessel.check_permission("org1", "u1", "content_sources_repository_upload")
    assert stub.Check.call_count == 2


@pytest.mark.usefixtures("fetch_workspace")
def test_expired_entry_is_a_miss(stub, decision_cache):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_FALSE)
    kessel.check_permission("org1", "u1", PERMISSION)
    [key] = decision_cache
    decision_cache[key] = json.dumps({"allowed": True, "expires_at": time.time() - 1})

    assert kessel.check_permission("org1", "u1", PERMISSION) is False
    assert stub.Check.call_count == 2


@pytest.mark.usefixtures("fetch_workspace")
def test_corrupt_entry_is_a_miss(stub, decision_cache):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)
    kessel.check_permission("org1", "u1", PERMISSION)
    [key] = decision_cache
    decision_cache[key] = "not json"

    assert kessel.check_permission("org1", "u1", PERMISSION) is True
    assert stub.Check.call_count == 2


@pytest.mark.usefixtures("fetch_workspace")
def test_error_not_cached(stub, decision_cache):
    stub.Check.side_effect = RuntimeError("unavailable")
    with pytest.raises(RuntimeError):
        kessel.check_permission("org1", "u1", PERMISSION)
    assert decision_cache == {}

    stub.Check.side_effect = None
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)
    assert kessel.check_permission("org1", "u1", PERMISSION) is True


@pytest.mark.usefixtures("fetch_workspace")
def test_cache_read_failure_falls_back_to_live_check(stub, caplog):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    with patch.object(kessel.KesselContentGuardCache, "get", side_effect=RuntimeError("WRONGTYPE")):
        assert kessel.check_permission("org1", "u1", PERMISSION) is True

    assert stub.Check.call_count == 1
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "cache" in record.getMessage()
    assert "WRONGTYPE" in record.getMessage()


@pytest.mark.usefixtures("fetch_workspace")
def test_cache_write_failure_keeps_live_decision(stub, caplog):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    with patch.object(kessel.KesselContentGuardCache, "set", side_effect=RuntimeError("OOM")):
        assert kessel.check_permission("org1", "u1", PERMISSION) is True

    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "cache" in record.getMessage()
    assert "OOM" in record.getMessage()


@pytest.mark.usefixtures("fetch_workspace")
def test_cache_key_unambiguous_with_separator_in_values(stub):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)

    kessel.check_permission("a|b", "c", PERMISSION)
    kessel.check_permission("a", "b|c", PERMISSION)
    assert stub.Check.call_count == 2


@pytest.mark.usefixtures("fetch_workspace")
def test_non_boolean_cached_decision_is_a_miss(stub, decision_cache):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_FALSE)
    kessel.check_permission("org1", "u1", PERMISSION)
    [key] = decision_cache
    decision_cache[key] = json.dumps({"allowed": "false", "expires_at": time.time() + 600})

    assert kessel.check_permission("org1", "u1", PERMISSION) is False
    assert stub.Check.call_count == 2


@pytest.mark.usefixtures("fetch_workspace")
def test_expired_entry_is_deleted(stub, decision_cache):
    stub.Check.return_value = CheckResponse(allowed=ALLOWED_TRUE)
    kessel.check_permission("org1", "u1", PERMISSION)
    [key] = decision_cache
    decision_cache[key] = json.dumps({"allowed": True, "expires_at": time.time() - 1})
    stub.Check.side_effect = RuntimeError("unavailable")  # live check fails, so nothing is re-written

    with pytest.raises(RuntimeError):
        kessel.check_permission("org1", "u1", PERMISSION)
    assert key not in decision_cache
