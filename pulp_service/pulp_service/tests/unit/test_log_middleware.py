import importlib.util
import json
from base64 import b64encode
from pathlib import Path

import pytest

MIDDLEWARE_PATH = Path(__file__).resolve().parents[4] / "images" / "assets" / "log_middleware.py"


@pytest.fixture
def middleware():
    if not MIDDLEWARE_PATH.exists():
        pytest.skip("images/assets/log_middleware.py is not available in this test environment")
    spec = importlib.util.spec_from_file_location("log_middleware", MIDDLEWARE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    seen = {}

    def app(environ, _start_response):
        seen.update(environ)
        return []

    return module.UserExtractionMiddleware(app), seen


def call_with_identity(middleware, identity):
    wrapped, seen = middleware
    header = b64encode(json.dumps({"identity": identity}).encode()).decode()
    wrapped({"HTTP_X_RH_IDENTITY": header}, lambda *_: None)
    return seen


def test_service_account_username_is_logged(middleware):
    environ = call_with_identity(
        middleware,
        {"type": "ServiceAccount", "org_id": "321", "service_account": {"username": "service-account-123-456"}},
    )
    assert environ["REMOTE_USER"] == "service-account-123-456"
    assert environ["ORG_ID"] == "321"


def test_user_username_still_wins(middleware):
    environ = call_with_identity(
        middleware,
        {"org_id": "321", "user": {"username": "jane"}, "service_account": {"username": "service-account-1"}},
    )
    assert environ["REMOTE_USER"] == "jane"
