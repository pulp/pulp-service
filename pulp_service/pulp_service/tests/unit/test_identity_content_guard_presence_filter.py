"""
Unit tests for the overridden ``HeaderContentGuard`` jq handling.

pulpcore 3.124.0 (CVE-2026-123084) only evaluates dotted-path jq filters unless the insecure
setting is enabled. ``pulp_service.app.header_content_guard_overrides`` adds two further
kinds of filter that stay safe to evaluate:

* constant string literals (``'""'``, ``'"identity-present"'``), evaluated without jq at all;
* filters accepted by the service's restricted jq policy
  (``pulp_service.app.jq_filter_policy``), which validates a small grammar before handing the
  filter to jq with the environment shadowed.

Everything that could loop, allocate unboundedly, raise, or read the environment stays
rejected, so the invasive setting remains unnecessary.
"""

import json
from base64 import b64encode
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from django.conf import settings
from rest_framework.serializers import ValidationError

from pulpcore.app.models import HeaderContentGuard
from pulpcore.app.serializers import HeaderContentGuardSerializer

from pulp_service.app.constants import DEFAULT_IDENTITY_CONTENT_GUARD_NAME
from pulp_service.exceptions import AuthenticationError

IDENTITY = {"identity": {"org_id": "12345", "type": "User", "user": {"username": "jdoe"}}}

MULTI_CLAIM = '(.identity | [.org_id, .user.username]) == ["12345", "jdoe"] | tostring'
CONDITIONAL = 'if (.identity.org_id // "") != "" then "ok" else "no" end'

# Filters that must stay rejected: each could loop, allocate unboundedly, raise, or read the
# environment inside the content app.
DANGEROUS_FILTERS = [
    pytest.param("env", id="env"),
    pytest.param("$ENV", id="dollar-env"),
    pytest.param("env.HOME", id="env-member"),
    pytest.param('env | ""', id="env-pipe"),
    pytest.param('"" | env', id="pipe-env"),
    pytest.param("def f: f; f", id="infinite-recursion"),
    pytest.param("recurse", id="recurse"),
    pytest.param("range(1000000)", id="range"),
    pytest.param("limit(1; .)", id="limit"),
    pytest.param("1/0", id="division"),
    pytest.param("1 + 1", id="arithmetic"),
    pytest.param('error("boom")', id="error"),
    pytest.param("halt_error(1)", id="halt-error"),
    pytest.param("input", id="input"),
    pytest.param("inputs", id="inputs"),
    pytest.param("debug", id="debug"),
    pytest.param("$__loc__", id="loc"),
    pytest.param('"\\(.identity.org_id)"', id="string-interpolation"),
]


def _b64(raw):
    return b64encode(raw).decode()


def _identity_header(identity=None):
    return _b64(json.dumps(IDENTITY if identity is None else identity).encode())


def _request(headers):
    return MagicMock(headers=headers)


def _identity_guard(**overrides):
    """Mirror the guard created by signals._provision_domain_content_guards."""
    fields = {
        # An explicit domain skips the get_domain_pk() default, so no database is needed.
        "pulp_domain_id": uuid4(),
        "name": DEFAULT_IDENTITY_CONTENT_GUARD_NAME,
        "header_name": "x-rh-identity",
        "header_value": "",
        "jq_filter": '""',
    }
    fields.update(overrides)
    return HeaderContentGuard(**fields)


def test_insecure_jq_processing_is_disabled():
    assert settings.ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT is False


class TestPresenceOnlyFilter:
    def test_valid_identity_header_is_permitted(self):
        _identity_guard().permit(_request({"x-rh-identity": _identity_header()}))

    def test_any_valid_json_document_is_permitted(self):
        _identity_guard().permit(_request({"x-rh-identity": _identity_header({"unrelated": True})}))

    def test_missing_header_requires_authentication(self):
        with pytest.raises(AuthenticationError):
            _identity_guard().permit(_request({}))

    def test_empty_header_requires_authentication(self):
        with pytest.raises(AuthenticationError):
            _identity_guard().permit(_request({"x-rh-identity": ""}))

    @pytest.mark.parametrize(
        "header",
        [
            pytest.param(_b64(b"not json"), id="invalid-json"),
            pytest.param(_b64(b"\xff\xfe\xfd"), id="not-utf8"),
            pytest.param("e30", id="bad-base64-padding"),
        ],
    )
    def test_malformed_header_is_denied(self, header):
        with pytest.raises(PermissionError, match="Access denied") as exc_info:
            _identity_guard().permit(_request({"x-rh-identity": header}))

        assert not isinstance(exc_info.value, AuthenticationError)

    def test_header_value_is_still_compared(self):
        guard = _identity_guard(header_value="something-else")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestConstantStringLiteralFilter:
    """HeaderContentGuard keeps constants as a presence-only sentinel; FeatureContentGuard cannot.

    The two guard types differ on purpose: here the value only has to match a sentinel, so a
    constant is correct. PULP-2979 rejects constants for FeatureContentGuard, where the value is
    the identity being authorized, and must not remove this idiom for header guards.
    """

    @pytest.mark.parametrize(
        "jq_filter,header_value",
        [
            ('""', ""),
            ('"identity-present"', "identity-present"),
            ('"x"', "x"),
            ('"a b"', "a b"),
            ('"\u2028"', "\u2028"),
        ],
    )
    def test_constant_string_filter_is_permitted(self, jq_filter, header_value):
        guard = _identity_guard(jq_filter=jq_filter, header_value=header_value)

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_migration_identity_guard_is_permitted(self):
        guard = _identity_guard(header_value="identity-present", jq_filter='"identity-present"')

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_constant_string_filter_ignores_header_content(self):
        guard = _identity_guard(header_value="identity-present", jq_filter='"identity-present"')

        guard.permit(_request({"x-rh-identity": _identity_header({"unrelated": True})}))

    def test_constant_string_filter_mismatch_is_denied(self):
        guard = _identity_guard(header_value="not-identity-present", jq_filter='"identity-present"')

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestDottedPathFilter:
    def test_dotted_path_filter_still_works(self):
        guard = _identity_guard(jq_filter=".identity.org_id", header_value="12345")

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_dotted_path_filter_mismatch_is_denied(self):
        guard = _identity_guard(jq_filter=".identity.org_id", header_value="99999")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestCveMitigationPreserved:
    """Filters that could run unbounded or read the environment stay rejected."""

    @pytest.mark.parametrize("jq_filter", DANGEROUS_FILTERS)
    def test_dangerous_filter_is_misconfigured(self, jq_filter):
        guard = _identity_guard(jq_filter=jq_filter)

        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestPolicyFilters:
    """Deployed non-dotted filters keep working through the restricted jq policy."""

    def test_multi_claim_filter_matches(self):
        guard = _identity_guard(jq_filter=MULTI_CLAIM, header_value="true")

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_multi_claim_filter_mismatches(self):
        guard = _identity_guard(jq_filter=MULTI_CLAIM, header_value="false")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_conditional_filter(self):
        guard = _identity_guard(jq_filter=CONDITIONAL, header_value="ok")

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_conditional_filter_other_branch(self):
        guard = _identity_guard(jq_filter=CONDITIONAL, header_value="ok")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header({"identity": {"org_id": ""}})}))

    def test_filter_on_wrong_header_shape_is_denied(self):
        # jq raises when indexing a string; the guard must deny rather than surface a 500.
        guard = _identity_guard(jq_filter='(.identity.org_id // "") == "12345" | tostring', header_value="true")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header({"identity": "not-an-object"})}))

    def test_missing_path_does_not_permit(self):
        guard = _identity_guard(jq_filter='.identity.missing == "x" | tostring', header_value="true")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestSerializerValidation:
    """The API accepts the same filters as permit(), so a full update of a default guard works."""

    @pytest.mark.parametrize(
        "jq_filter",
        [
            None,
            '""',
            '"identity-present"',
            '"x"',
            '"" ',
            " .identity.org_id",
            ".identity.org_id",
            ".identity | .org_id",
            '"\u2028"',
            MULTI_CLAIM,
            CONDITIONAL,
        ],
    )
    def test_accepted_filters(self, jq_filter):
        assert HeaderContentGuardSerializer().validate_jq_filter(jq_filter) == jq_filter

    @pytest.mark.parametrize("jq_filter", DANGEROUS_FILTERS)
    def test_rejected_filters(self, jq_filter):
        with pytest.raises(ValidationError):
            HeaderContentGuardSerializer().validate_jq_filter(jq_filter)
