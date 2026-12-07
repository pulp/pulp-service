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
    evaluate_policy_filter,
    evaluate_unrestricted_filter,
    is_allowed_filter,
    validate_filter,
)

IDENTITY = {
    "identity": {
        "org_id": "20463883",
        "type": "User",
        "user": {"username": "ib-crc-stage.packages.stage.redhat.com"},
    }
}

MULTI_CLAIM = (
    '(.identity | [.org_id, .user.username]) == ["20463883", "ib-crc-stage.packages.stage.redhat.com"] | tostring'
)

# Filter shapes observed on deployed guards. ``None`` (a plain decoded-header comparison) and
# simple dotted paths are handled by pulpcore before this policy is consulted; they are listed
# so the corpus stays a complete description of what is in the wild.
DEPLOYED_FILTERS = [
    '""',
    '"identity-present"',
    ".identity.org_id",
    ".identity.x509.subject_dn",
    MULTI_CLAIM,
    'if (.identity.org_id // "") != "" then "ok" else "no" end',
]

# Allowed constructs that are not currently deployed but are part of the grammar.
ALLOWED_EXTRA_FILTERS = [
    ".",
    "[]",
    "(.)",
    ".identity",
    "tostring",
    ".identity | tostring",
    'if true then "a" else "b" end',
    "true",
    "false",
    "null",
    "42",
    "3.5",
    '"a\\"b"',
    '"a\\u0041"',
    '"multi word value"',
    '"a\tb"',
    "[.identity.org_id]",
    "[.identity.org_id, .identity.type]",
    '.identity.org_id == "20463883"',
    '.identity.org_id != "20463883"',
    '.identity.org_id // "fallback"',
    '(.identity.org_id // "") != ""',
]

# Filters that must never be accepted. Each entry is something that would otherwise let a
# tenant loop, allocate, raise, or read the environment inside the content app.
HOSTILE_FILTERS = [
    pytest.param("env", id="env"),
    pytest.param("$ENV", id="dollar-env"),
    pytest.param("env.HOME", id="env-member"),
    pytest.param("$ENV.HOME", id="dollar-env-member"),
    pytest.param('env | ""', id="env-pipe"),
    pytest.param("def f: f; f", id="infinite-recursion"),
    pytest.param("def env: $ENV; env", id="redefine-env"),
    pytest.param("recurse", id="recurse"),
    pytest.param("range(1000000)", id="range"),
    pytest.param("range(1; 3)", id="range-two-args"),
    pytest.param("limit(1; .)", id="limit"),
    pytest.param("while(true; .)", id="while"),
    pytest.param("until(true; .)", id="until"),
    pytest.param("repeat(.)", id="repeat"),
    pytest.param("1e9", id="exponent-number"),
    pytest.param("1/0", id="division-by-zero"),
    pytest.param("1 + 1", id="addition"),
    pytest.param(".identity.org_id and true", id="and"),
    pytest.param(".identity.org_id or true", id="or"),
    pytest.param("true | not", id="not"),
    pytest.param('error("boom")', id="error"),
    pytest.param("halt", id="halt"),
    pytest.param("halt_error(1)", id="halt-error"),
    pytest.param("input", id="input"),
    pytest.param("inputs", id="inputs"),
    pytest.param("debug", id="debug"),
    pytest.param("stderr", id="stderr"),
    pytest.param("$__loc__", id="loc"),
    pytest.param("input_filename", id="input-filename"),
    pytest.param('"\\(.identity.org_id)"', id="string-interpolation"),
    pytest.param('"a\\x41"', id="invalid-escape"),
    pytest.param('"\\u004"', id="short-unicode-escape"),
    pytest.param('"\\uZZZZ"', id="non-hex-unicode-escape"),
    pytest.param("|".join(["[.,.,.]"] * 18) + " | tostring", id="amplification-18-stages"),
    pytest.param("|".join(["[.,.]"] * 30) + " | tostring", id="amplification-30-stages"),
    pytest.param("[.]", id="array-of-identity"),
    pytest.param("[[.identity.org_id]]", id="nested-array"),
    pytest.param("[.identity | .org_id]", id="pipe-inside-array"),
    pytest.param("(. identity)", id="space-after-dot"),
    pytest.param(".identity. org_id", id="space-after-inner-dot"),
    pytest.param(". identity", id="space-before-key"),
    pytest.param("ascii", id="ascii"),
    pytest.param("length", id="length"),
    pytest.param("keys", id="keys"),
    pytest.param("@base64d", id="format"),
    pytest.param('getpath(["identity", "org_id"])', id="getpath"),
    pytest.param('."identity"', id="quoted-key"),
    pytest.param('.["identity"]', id="bracket-string-key"),
    pytest.param('.identity.org_id = "x"', id="assignment"),
    pytest.param(".identity as $x | $x", id="as-binding"),
    pytest.param("reduce .[] as $i (0; . + $i)", id="reduce"),
    pytest.param("foreach .[] as $i (0; . + $i)", id="foreach"),
    pytest.param(".identity[0]", id="index"),
    pytest.param(".identity[]", id="iterate"),
    pytest.param(".[]", id="iterate-root"),
    pytest.param(".identity?.org_id", id="optional"),
    pytest.param("?// true", id="destructure-alternative"),
    pytest.param(".. | .org_id?", id="recursive-descent"),
    pytest.param("if true then 1 else 2 end | . + 1", id="arithmetic-after-if"),
    pytest.param('"a\nb"', id="newline-in-string"),
    pytest.param('"unterminated', id="unterminated-string"),
    pytest.param(".identity.org_id |", id="trailing-pipe"),
    pytest.param("| .identity", id="leading-pipe"),
    pytest.param("", id="empty"),
    pytest.param("   ", id="whitespace"),
    pytest.param("not-a-filter", id="bareword-with-dash"),
    pytest.param(".identity.org_id;", id="semicolon"),
    pytest.param("if true then 1 end", id="if-without-else"),
    pytest.param(".if", id="reserved-key"),
    pytest.param("[1, 2", id="unclosed-array"),
    pytest.param("(1", id="unclosed-paren"),
]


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
