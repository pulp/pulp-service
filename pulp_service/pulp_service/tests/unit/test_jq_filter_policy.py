"""
Tests for the restrictive ``jq_filter`` policy (``jq_filter_policy``).

Two properties matter:

* every filter shape that is actually deployed is accepted, and
* nothing that can loop, allocate unboundedly, raise, or read the environment is accepted.

The accepted corpus comes from live content guards (a 40-domain sample of stage). Semantic
parity with jq is asserted directly against the jq engine, so a change in this module cannot
silently change an access decision.
"""

import jq
import pytest

from pulp_service.app.jq_filter_policy import (
    PolicyError,
    PolicyEvaluationError,
    _compile,
    evaluate_policy_filter,
    evaluate_unrestricted_filter,
    is_allowed_filter,
    validate_filter,
)
from pulp_service.tests.unit.jq_filter_corpus import (
    ALLOWED_EXTRA_FILTERS,
    DEPLOYED_FILTERS,
    HOSTILE_FILTERS,
    IDENTITY,
    MULTI_CLAIM,
)


class TestCorpus:
    @pytest.mark.parametrize("source", DEPLOYED_FILTERS)
    def test_deployed_filters_are_allowed(self, source):
        assert is_allowed_filter(source), source

    @pytest.mark.parametrize("source", ALLOWED_EXTRA_FILTERS)
    def test_grammar_extras_are_allowed(self, source):
        assert is_allowed_filter(source), source

    @pytest.mark.parametrize("source", HOSTILE_FILTERS)
    def test_hostile_filters_are_rejected(self, source):
        assert not is_allowed_filter(source), source

    @pytest.mark.parametrize("source", DEPLOYED_FILTERS)
    def test_deployed_filters_evaluate_like_jq(self, source):
        # Parity with jq is the whole point: the policy must change what is *allowed*, never
        # what an allowed filter *means*. ``evaluate_policy_filter`` uses the real engine, so
        # this asserts the prelude does not perturb results.
        assert evaluate_policy_filter(source, IDENTITY) == jq.compile(source).input_value(IDENTITY).first()


class TestEnvironmentShadowing:
    def test_unrestricted_evaluator_shadows_env(self):
        # Exercise the production evaluator, not a hand-built prelude, so the assertion still
        # holds if evaluate_unrestricted_filter stops using JQ_PRELUDE.
        assert evaluate_unrestricted_filter("env", {}) == {}
        assert evaluate_unrestricted_filter("$ENV", {}) == {}


class TestEvaluation:
    def test_missing_path_yields_null(self):
        # jq resolves a missing key to null rather than raising; the guard then denies because
        # the value cannot equal a non-null header_value.
        assert evaluate_policy_filter(".identity.org_id", {"unrelated": True}) is None

    def test_wrong_type_is_denied_not_raised(self):
        # jq raises when indexing a string; a guard must deny rather than surface a 500.
        with pytest.raises(PolicyEvaluationError):
            evaluate_policy_filter(".identity.org_id", {"identity": "not-an-object"})

    def test_rejected_filter_is_not_evaluated(self):
        with pytest.raises(PolicyError):
            evaluate_policy_filter("env", IDENTITY)

    def test_multi_claim_filter_matches(self):
        assert evaluate_policy_filter(MULTI_CLAIM, IDENTITY) == "true"

    def test_multi_claim_filter_mismatches(self):
        source = '(.identity | [.org_id, .user.username]) == ["other", "user"] | tostring'
        assert evaluate_policy_filter(source, IDENTITY) == "false"

    def test_alternative_operator(self):
        assert evaluate_policy_filter('if (.identity.org_id // "") != "" then "ok" else "no" end', IDENTITY) == "ok"
        assert evaluate_policy_filter('if (.identity.missing // "") != "" then "ok" else "no" end', IDENTITY) == "no"


class TestCompilation:
    def test_program_is_compiled_once_per_filter(self):
        # Compiling costs ~1.1 ms against ~0.008 ms to evaluate, so a cache miss per request
        # would dominate the guard's cost in the content app.
        source = ".identity.org_id"
        _compile.cache_clear()
        evaluate_policy_filter(source, IDENTITY)
        first = _compile.cache_info().misses
        for _ in range(5):
            evaluate_policy_filter(source, IDENTITY)

        assert first == 1
        assert _compile.cache_info().hits == 5

    def test_nul_byte_is_rejected(self):
        # jq embeds the filter in a C string, so a literal NUL truncates it and cannot compile.
        assert not is_allowed_filter('"a\x00b"')


class TestValidator:
    def test_rejects_non_string(self):
        with pytest.raises(PolicyError):
            validate_filter(None)

    def test_rejects_oversized(self):
        with pytest.raises(PolicyError):
            validate_filter('"' + "a" * 1024 + '"')

    def test_rejects_deep_nesting(self):
        with pytest.raises(PolicyError):
            validate_filter("(" * 40 + "." + ")" * 40)

    def test_accepts_nesting_within_limit(self):
        validate_filter("(" * 5 + "." + ")" * 5)
