"""
Shared corpus of ``jq_filter`` values for the content-guard tests.

One list, used by both the policy tests and the guard-level tests, so the two layers cannot
drift: a filter accepted by ``is_allowed_filter()`` must also be accepted by
``HeaderContentGuardSerializer`` and handled the same way by ``permit()``.

``DEPLOYED_FILTERS`` are shapes observed on live content guards (a 40-domain sample of stage).
``HOSTILE_FILTERS`` are the constructs that must never reach jq: each would let a tenant loop,
allocate unboundedly, raise, or read the environment inside the content app.
"""

import pytest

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
    'has("identity") | tostring',
    '"hosted-pulp-identity"',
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
    ".if",
    ".then",
    '.identity.org_id // "fallback"',
    'has("identity")',
    'has("user.username")',
    'has("a") | has("b")',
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
    pytest.param("has(.identity)", id="has-non-literal-argument"),
    pytest.param("has(1)", id="has-number-argument"),
    pytest.param('has("a", "b")', id="has-two-arguments"),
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
    pytest.param('"a\x00b"', id="nul-byte-in-string"),
    pytest.param('"a\nb"', id="newline-in-string"),
    pytest.param('"unterminated', id="unterminated-string"),
    pytest.param(".identity.org_id |", id="trailing-pipe"),
    pytest.param("| .identity", id="leading-pipe"),
    pytest.param("", id="empty"),
    pytest.param("   ", id="whitespace"),
    pytest.param("not-a-filter", id="bareword-with-dash"),
    pytest.param(".identity.org_id;", id="semicolon"),
    pytest.param("if true then 1 end", id="if-without-else"),
    pytest.param("[1, 2", id="unclosed-array"),
    pytest.param("(1", id="unclosed-paren"),
]
