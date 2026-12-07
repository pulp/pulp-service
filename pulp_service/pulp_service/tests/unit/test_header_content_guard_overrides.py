"""
Tests that the startup override is installed and behaves like the patch it replaces.

These assert the *installed* method, not the module function, so a change to
``PulpServicePluginAppConfig.ready()`` cannot silently drop the override.
"""

import json
from base64 import b64encode
from unittest import mock
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from django.test import override_settings
from rest_framework.serializers import ValidationError

from pulpcore.app.models import HeaderContentGuard
from pulpcore.app.serializers import HeaderContentGuardSerializer

from pulp_service.app import header_content_guard_overrides
from pulp_service.exceptions import AuthenticationError

IDENTITY = {"identity": {"org_id": "12345", "type": "User", "user": {"username": "jdoe"}}}


def _b64(raw):
    return b64encode(raw).decode()


def _identity_header(identity=None):
    return _b64(json.dumps(IDENTITY if identity is None else identity).encode())


def _request(headers):
    return MagicMock(headers=headers)


def _guard(**overrides):
    fields = {
        "pulp_domain_id": uuid4(),
        "name": "hosted-pulp-default-identity-check",
        "header_name": "x-rh-identity",
        "header_value": "",
        "jq_filter": '""',
    }
    fields.update(overrides)
    return HeaderContentGuard(**fields)


class TestOverrideInstalled:
    def test_permit_is_overridden(self):
        assert HeaderContentGuard.permit is header_content_guard_overrides.permit

    def test_serializer_validator_is_overridden(self):
        assert HeaderContentGuardSerializer.validate_jq_filter is header_content_guard_overrides.validate_jq_filter

    def test_override_is_idempotent(self):
        header_content_guard_overrides.apply_header_content_guard_overrides()

        assert HeaderContentGuard.permit is header_content_guard_overrides.permit


class TestPermitBehaviour:
    def test_missing_identity_header_challenges(self):
        with pytest.raises(AuthenticationError):
            _guard().permit(_request({}))

    def test_missing_other_header_is_denied(self):
        guard = _guard(header_name="x-pulp-vpn-verified", header_value="true")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({}))

    def test_constant_literal_filter(self):
        _guard(header_value="", jq_filter='""').permit(_request({"x-rh-identity": _identity_header()}))
        _guard(header_value="identity-present", jq_filter='"identity-present"').permit(
            _request({"x-rh-identity": _identity_header()})
        )

    def test_dotted_path_filter(self):
        _guard(jq_filter=".identity.org_id", header_value="12345").permit(
            _request({"x-rh-identity": _identity_header()})
        )

    def test_dotted_path_mismatch_is_denied(self):
        with pytest.raises(PermissionError, match="Access denied"):
            _guard(jq_filter=".identity.org_id", header_value="99999").permit(
                _request({"x-rh-identity": _identity_header()})
            )

    def test_no_filter_compares_decoded_header(self):
        _guard(jq_filter=None, header_value="plain").permit(_request({"x-rh-identity": _b64(b"plain")}))

    def test_dotted_path_on_wrong_shape_is_denied_not_raised(self):
        # jq and reduce both raise here; the override must deny rather than surface a 500.
        with pytest.raises(PermissionError, match="Access denied"):
            _guard(jq_filter=".identity.org_id", header_value="12345").permit(
                _request({"x-rh-identity": _identity_header({"identity": "not-an-object"})})
            )

    @pytest.mark.parametrize("jq_filter", ["env", "def f: f; f", "range(1000000)", 'error("boom")', "1/0", "recurse"])
    def test_filter_outside_policy_is_misconfigured(self, jq_filter):
        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            _guard(jq_filter=jq_filter).permit(_request({"x-rh-identity": _identity_header()}))

    def test_malformed_base64_is_denied(self):
        with pytest.raises(PermissionError, match="Access denied"):
            _guard().permit(_request({"x-rh-identity": "e30"}))

    def test_invalid_json_is_denied(self):
        with pytest.raises(PermissionError, match="Access denied"):
            _guard(jq_filter=".identity.org_id", header_value="12345").permit(
                _request({"x-rh-identity": _b64(b"not json")})
            )

    def test_non_utf8_without_filter_is_denied(self):
        # decode("utf8") outside a handler would otherwise surface a 500.
        guard = _guard(jq_filter=None, header_value="plain")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _b64(b"\xff\xfe\xfd")}))

    def test_deeply_nested_json_is_denied(self):
        # Inject the decoder failure: asserting only "denied" would also pass when the header
        # happens to decode and a later TypeError denies, proving nothing about RecursionError.
        guard = _guard(jq_filter=".identity.org_id", header_value="12345")

        with (
            mock.patch(
                "pulp_service.app.header_content_guard_overrides.json.loads",
                side_effect=RecursionError("maximum recursion depth exceeded"),
            ) as loads,
            pytest.raises(PermissionError, match="Access denied"),
        ):
            guard.permit(_request({"x-rh-identity": _identity_header()}))

        loads.assert_called_once()


class TestInsecureSettingIsAnEscapeHatch:
    """The deprecated setting must behave like upstream in both the serializer and permit()."""

    OUTSIDE_GRAMMAR = ".. | .identity.org_id?"

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_serializer_accepts_any_filter(self):
        assert HeaderContentGuardSerializer().validate_jq_filter("env") == "env"

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_permit_evaluates_filters_outside_the_grammar(self):
        # Regression: the serializer accepted this filter while permit() rejected it, so an
        # operator turning the setting on would still get 403s.
        guard = _guard(jq_filter=self.OUTSIDE_GRAMMAR, header_value="12345")

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=False)
    def test_setting_off_rejects_the_same_filter(self):
        guard = _guard(jq_filter=self.OUTSIDE_GRAMMAR, header_value="12345")

        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestSerializerBehaviour:
    @pytest.mark.parametrize(
        "jq_filter",
        [None, '""', '"identity-present"', ".identity.org_id", '(.identity | [.org_id]) == ["12345"]'],
    )
    def test_accepts_same_filters_as_permit(self, jq_filter):
        assert HeaderContentGuardSerializer().validate_jq_filter(jq_filter) == jq_filter

    @pytest.mark.parametrize("jq_filter", ["env", "def f: f; f", "1/0", "recurse", "input"])
    def test_rejects_filters_outside_policy(self, jq_filter):
        with pytest.raises(ValidationError):
            HeaderContentGuardSerializer().validate_jq_filter(jq_filter)

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_insecure_setting_bypasses_validation(self):
        # Upstream behaviour: the deprecated setting disables the restriction entirely.
        assert HeaderContentGuardSerializer().validate_jq_filter("env") == "env"
