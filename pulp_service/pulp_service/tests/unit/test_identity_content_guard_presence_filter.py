"""
Unit tests for constant string-literal ``jq_filter`` HeaderContentGuards (patch 0086).

pulpcore 3.124.0 (CVE-2026-123084) only evaluates dotted-path jq filters unless the insecure
setting is enabled. Patch 0086 keeps constant string-literal filters working (in ``permit()`` and
in API validation) without enabling that setting. This covers both the per-domain identity guard
created by ``_provision_domain_content_guards`` (``jq_filter='""'``) and the canonical
``hosted-pulp-default-identity-check`` migration guard (``jq_filter='"identity-present"'``).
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


class TestCveMitigationPreserved:
    # Where possible, header_value is what the filter would produce if jq ran it, so evaluating
    # the filter would permit the request. Matching the message tells a rejection apart from an
    # evaluated filter whose result merely mismatched ("Access denied.").
    @pytest.mark.parametrize(
        ("jq_filter", "header_value"),
        [
            ('"\\(.identity.org_id)"', "12345"),
            ('"\\u0041"', "A"),
            ('"a\\"b"', 'a"b'),
            ('"a\\\\b"', "a\\b"),
            ('"a\tb"', "a\tb"),
            ('"a\x00b"', "a\x00b"),
            ('"" ', ""),
            ('""\n', ""),
            (' ""', ""),
            ('""|""', ""),
            (".identity | .org_id", "12345"),
            (".identity.org_id | tostring", "12345"),
            ('if true then "" else "" end', ""),
            ("$ENV", ""),
            ('env | ""', ""),
            ('"" | env', ""),
        ],
    )
    def test_other_non_dotted_filters_are_rejected(self, jq_filter, header_value):
        guard = _identity_guard(jq_filter=jq_filter, header_value=header_value)

        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_dotted_path_filter_still_works(self):
        guard = _identity_guard(jq_filter=".identity.org_id", header_value="12345")

        guard.permit(_request({"x-rh-identity": _identity_header()}))

    def test_dotted_path_filter_mismatch_is_denied(self):
        guard = _identity_guard(jq_filter=".identity.org_id", header_value="99999")

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": _identity_header()}))


class TestConstantStringLiteralFilter:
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


class TestSerializerValidation:
    """The API accepts the same filters as permit(), so a full update of a default guard works."""

    @pytest.mark.parametrize("jq_filter", ['""', '"identity-present"', '"x"', ".identity.org_id", None])
    def test_accepted_filters(self, jq_filter):
        assert HeaderContentGuardSerializer().validate_jq_filter(jq_filter) == jq_filter

    @pytest.mark.parametrize(
        "jq_filter",
        [
            '"" ',
            '""\n',
            ' ""',
            '"',
            '"a',
            '"\\(.identity.org_id)"',
            '"\\u0041"',
            '"a\\"b"',
            '"a\tb"',
            ".identity | .org_id",
            "$ENV",
            '"" | env',
        ],
    )
    def test_rejected_filters(self, jq_filter):
        with pytest.raises(ValidationError):
            HeaderContentGuardSerializer().validate_jq_filter(jq_filter)
