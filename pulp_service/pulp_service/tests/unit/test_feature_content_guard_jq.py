"""
``FeatureContentGuard`` must evaluate ``jq_filter`` under the same restriction as
``HeaderContentGuard``.

The guard overrides ``permit()`` and previously called ``jq.compile()`` directly, with no
settings gate and no serializer validation, so a guard author could run arbitrary jq in the
content app regardless of ``ALLOW_INSECURE_...`` (CVE-2026-123084). These tests pin the shared
policy for both the runtime and the API path.
"""

import json
from base64 import b64encode
from unittest import mock
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from django.test import override_settings
from rest_framework.serializers import ValidationError

from pulp_service.app.models import FeatureContentGuard
from pulp_service.app.serializers import FeatureContentGuardSerializer
from pulp_service.tests.unit.jq_filter_corpus import HOSTILE_FILTERS

IDENTITY = {
    "identity": {
        "org_id": "12345",
        "account_number": "54321",
        "type": "User",
        "user": {"username": "jdoe"},
    }
}

DOTTED = ".identity.account_number"
POLICY = '(.identity | [.org_id, .account_number]) == ["12345", "54321"] | tostring'

# The shared corpus, so this guard cannot drift from HeaderContentGuard's coverage. The
# empty filter is not a filter at all and is handled separately below.
GUARD_HOSTILE_FILTERS = [f for f in HOSTILE_FILTERS if f.values[0]]


def _b64(raw):
    return b64encode(raw).decode()


def _header(identity=None):
    return _b64(json.dumps(IDENTITY if identity is None else identity).encode())


def _request(headers):
    return MagicMock(headers=headers)


def _guard(**overrides):
    fields = {
        "pulp_domain_id": uuid4(),
        "name": "feature-guard",
        "header_name": "x-rh-identity",
        "header_value": "",
        "jq_filter": DOTTED,
        "features": ["some-feature"],
    }
    fields.update(overrides)
    return FeatureContentGuard(**fields)


def _permit(guard, identity=None):
    """Call permit() with the Features Service stubbed to allow."""
    with mock.patch("pulp_service.app.models.check_subscription", return_value=True) as check_subscription:
        guard.permit(_request({"x-rh-identity": _header(identity)}))
    return check_subscription


class TestRuntime:
    def test_dotted_path_extracts_the_account_id(self):
        check_subscription = _permit(_guard())

        check_subscription.assert_called_once()
        assert check_subscription.call_args.args[0] == "54321"

    def test_policy_filter_still_works(self):
        check_subscription = _permit(_guard(jq_filter=POLICY))

        assert check_subscription.call_args.args[0] == "true"

    @pytest.mark.parametrize("jq_filter", ['""', '"12345"', '"identity-present"'])
    def test_constant_literal_filter_is_misconfigured(self, jq_filter):
        # A constant ignores the header, so every requester would be authorized as one account.
        # HeaderContentGuard keeps this idiom as a presence-only sentinel; this guard cannot.
        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            _permit(_guard(jq_filter=jq_filter))

    @pytest.mark.parametrize("jq_filter", GUARD_HOSTILE_FILTERS)
    def test_hostile_filter_is_rejected(self, jq_filter):
        # Rejected as misconfigured without ever reaching jq.
        guard = _guard(jq_filter=jq_filter)

        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            _permit(guard)

    @pytest.mark.parametrize("jq_filter", GUARD_HOSTILE_FILTERS)
    def test_hostile_filter_never_reaches_jq(self, jq_filter):
        # The message assertion elsewhere pins that this is the misconfiguration path; assert the
        # stronger property directly too: jq is never compiled for an out-of-policy filter.
        guard = _guard(jq_filter=jq_filter)

        with (
            mock.patch(
                "pulp_service.app.jq_filter_policy._compile",
                side_effect=AssertionError("jq must not be compiled for a rejected filter"),
            ) as compile_mock,
            pytest.raises(PermissionError, match="ContentGuard misconfigured"),
        ):
            _permit(guard)

        compile_mock.assert_not_called()

    def test_wrong_header_shape_denies_instead_of_raising(self):
        # jq raises when indexing a string; that must deny, not surface a 500.
        guard = _guard()

        with (
            mock.patch("pulp_service.app.models.check_subscription", return_value=True),
            pytest.raises(PermissionError, match="Access denied"),
        ):
            guard.permit(_request({"x-rh-identity": _header({"identity": "not-an-object"})}))

    def test_missing_identity_header_challenges(self):
        from pulp_service.exceptions import AuthenticationError

        with pytest.raises(AuthenticationError):
            _guard().permit(_request({}))

    def test_malformed_base64_is_denied(self):
        with pytest.raises(PermissionError, match="Access denied"):
            _guard().permit(_request({"x-rh-identity": "e30"}))

    def test_non_ascii_header_is_denied(self):
        # b64decode raises ValueError for non-ASCII input, which once escaped as a 500.
        with pytest.raises(PermissionError, match="Access denied"):
            _guard().permit(_request({"x-rh-identity": "é30="}))

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_no_result_filter_is_denied_not_raised(self):
        # Only reachable through the operator escape hatch: every grammar-allowed filter
        # produces a value. 'empty' yields none, so .first() raises StopIteration, which must
        # become a denial rather than escape permit() as a 500.
        with pytest.raises(PermissionError, match="Access denied"):
            _permit(_guard(jq_filter="empty"))

    def test_feature_denial_still_denies(self):
        guard = _guard()
        with (
            mock.patch("pulp_service.app.models.check_subscription", return_value=False),
            pytest.raises(PermissionError, match="Access denied"),
        ):
            guard.permit(_request({"x-rh-identity": _header()}))

    OUTSIDE_GRAMMAR = ".. | .identity.account_number?"

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_insecure_setting_is_an_escape_hatch(self):
        # Uses a filter the policy rejects, so it only passes because the flag is on.
        check_subscription = _permit(_guard(jq_filter=self.OUTSIDE_GRAMMAR))

        assert check_subscription.call_args.args[0] == "54321"

    def test_same_filter_is_rejected_with_the_flag_off(self):
        guard = _guard(jq_filter=self.OUTSIDE_GRAMMAR)

        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            _permit(guard)

    def test_missing_filter_is_misconfigured(self):
        # Stage has one legacy guard in this state; it must report a misconfiguration rather
        # than a plain denial, and must not reach jq with None.
        guard = _guard(jq_filter=None)

        with pytest.raises(PermissionError, match="ContentGuard misconfigured"):
            _permit(guard)

    @override_settings(AUTHENTICATION_HEADER_DEBUG=True)
    def test_deep_json_with_debug_logging_denies_not_raises(self):
        # The debug log re-parses the header; RecursionError there escaped permit() as a 500
        # before evaluate_guard_filter() could deny.
        guard = _guard()
        with (
            mock.patch(
                "pulp_service.app.models.json.loads",
                side_effect=RecursionError("maximum recursion depth exceeded"),
            ),
            pytest.raises(PermissionError, match="Access denied"),
        ):
            guard.permit(_request({"x-rh-identity": _header()}))

    def test_lone_surrogate_account_id_is_denied(self):
        # json.loads accepts an escaped lone surrogate, which cannot be UTF-8 encoded, so the
        # feature cache key raised and escaped permit() as a 500. check_subscription is
        # deliberately NOT mocked here: the encode happens before any cache lookup, so the real
        # function is what must convert it to a denial.
        guard = _guard()
        header = _header({"identity": {"account_number": "\ud800"}})

        with pytest.raises(PermissionError, match="Access denied"):
            guard.permit(_request({"x-rh-identity": header}))


class TestSerializer:
    @pytest.mark.parametrize("jq_filter", [DOTTED, POLICY])
    def test_accepts_filters_the_runtime_accepts(self, jq_filter):
        assert FeatureContentGuardSerializer().validate_jq_filter(jq_filter) == jq_filter

    @pytest.mark.parametrize("jq_filter", GUARD_HOSTILE_FILTERS)
    def test_rejects_filters_outside_the_policy(self, jq_filter):
        with pytest.raises(ValidationError):
            FeatureContentGuardSerializer().validate_jq_filter(jq_filter)

    @pytest.mark.django_db
    @pytest.mark.parametrize("payload", [{"jq_filter": None}, {"jq_filter": ""}])
    def test_create_with_an_unusable_filter_is_rejected(self, payload):
        base = {"name": "g", "header_name": "x-rh-identity", "features": ["f"]}
        base.update(payload)
        serializer = FeatureContentGuardSerializer(data=base)

        assert not serializer.is_valid()
        assert "jq_filter" in serializer.errors

    @pytest.mark.django_db
    def test_omitted_filter_is_rejected(self):
        # DRF skips validators for an omitted optional field, so this only holds because the
        # field is declared required. A guard without a filter can never extract an account id.
        serializer = FeatureContentGuardSerializer(
            data={"name": "g", "header_name": "x-rh-identity", "features": ["f"]}
        )

        assert not serializer.is_valid()
        assert "jq_filter" in serializer.errors

    @pytest.mark.django_db
    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_blank_filter_is_rejected_even_with_the_insecure_flag(self):
        # The flag bypasses the policy, so the blank check must not live only in the policy.
        serializer = FeatureContentGuardSerializer(
            data={"name": "g", "header_name": "x-rh-identity", "features": ["f"], "jq_filter": ""}
        )

        assert not serializer.is_valid()
        assert "jq_filter" in serializer.errors

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_insecure_flag_adds_no_compile_check(self):
        # Documents the escape hatch: any non-blank filter is accepted while the flag is on.
        assert FeatureContentGuardSerializer().validate_jq_filter("env") == "env"

    def test_null_filter_is_rejected(self):
        # A feature guard without a filter could only ever deny, so the API refuses it.
        with pytest.raises(ValidationError):
            FeatureContentGuardSerializer().validate_jq_filter(None)

    def test_empty_string_is_rejected_like_header_guards(self):
        with pytest.raises(ValidationError):
            FeatureContentGuardSerializer().validate_jq_filter("")

    @pytest.mark.parametrize("jq_filter", ['""', '"12345"', '"identity-present"'])
    def test_constant_filter_is_rejected(self, jq_filter):
        # The guard authorizes the account whose id the filter returns; a constant would
        # authorize every requester as that one account.
        with pytest.raises(ValidationError):
            FeatureContentGuardSerializer().validate_jq_filter(jq_filter)

    @pytest.mark.parametrize(
        "jq_filter",
        [
            pytest.param("env | .identity", id="dotted-substring"),
            pytest.param("x.identity.y", id="missing-leading-dot"),
            pytest.param(".identity | env", id="dotted-then-hostile"),
        ],
    )
    def test_policy_rejects_filters_that_merely_contain_a_dotted_path(self, jq_filter):
        # The fallback validator full-matches (pulpcore's RegexValidator, not Django's
        # search-based one), so a dotted path embedded in something else is still rejected.
        with pytest.raises(ValidationError):
            FeatureContentGuardSerializer().validate_jq_filter(jq_filter)

    def test_policy_accepts_a_bare_dotted_path(self):
        assert FeatureContentGuardSerializer().validate_jq_filter(".identity") == ".identity"

    @override_settings(ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT=True)
    def test_insecure_setting_bypasses_validation(self):
        assert FeatureContentGuardSerializer().validate_jq_filter("env") == "env"
