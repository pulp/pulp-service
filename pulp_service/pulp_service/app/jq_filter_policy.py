"""
A restrictive policy for ``jq_filter`` values used by content guards.

pulpcore 3.124.0 (CVE-2026-123084) stopped evaluating arbitrary jq in
``HeaderContentGuard.permit()`` unless
``ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT``
is enabled. The restricted path only accepts simple dotted paths.

Deployed guards, however, carry filters that are not dotted paths, such as::

    (.identity | [.org_id, .user.username]) == ["org", "user"] | tostring
    if (.identity.org_id // "") != "" then "ok" else "no" end

Rewriting those to dotted paths is not possible for the multi-claim cases, and
enabling the insecure setting restores the CVE. This module keeps the filters
working by *validating* them against a deliberately small grammar and then
evaluating them with the real jq engine.

Why validate instead of evaluating ourselves: re-implementing jq semantics
(null propagation, ``//`` as *alternative*, ``tostring`` formatting, ``==``
type strictness) would drift from jq and silently change access decisions.

Why validating makes running jq safe: the grammar has no ``def``, recursion,
``range``/``limit``, arithmetic, ``$``-variables, ``@``-formats, ``input``,
``error``/``halt``, or string interpolation. Every construct that could loop
forever, allocate unboundedly, raise a jq error, or read the environment is
unrepresentable. Environment access is additionally shadowed by
``JQ_PRELUDE``, matching what pulpcore's insecure path does.

Evaluation is still performed by jq in-process, so a filter is only as safe as
the grammar is complete. ``ALLOWED_*`` below is the whole language.

Grammar (``expr`` is the start symbol)::

    expr    := pipe
    pipe    := alt ( '|' alt )*
    alt     := cmp ( '//' cmp )*
    cmp     := term ( ( '==' | '!=' ) term )?
    term    := 'if' expr 'then' expr 'else' expr 'end'
             | '(' expr ')'
             | '[' ( scalar ( ',' scalar )* )? ']'
             | 'has' '(' STRING ')'
             | path | '.'
             | STRING | NUMBER | 'true' | 'false' | 'null'
             | 'tostring'
    scalar  := path | STRING | NUMBER | 'true' | 'false' | 'null'
    path    := SEGMENT+
"""

import re
import string
from functools import lru_cache
from gettext import gettext as _

import jq

# The prelude strips environment access from the program, as pulpcore does on its insecure
# path. A filter cannot redefine it, because ``def`` is not in the grammar.
JQ_PRELUDE = r"def env: {}; {} as $ENV |"
JQ_ARGS = {"JQ_BUILD_CONFIGURATION": "", "ARGS": {"positional": [], "named": {}}}

# Identifiers that are literals rather than function calls.
LITERAL_IDENTIFIERS = frozenset({"true", "false", "null"})

# Identifiers allowed to appear as a term. Extending this is the only way to widen the language.
# ``tostring`` takes no arguments; ``has`` takes exactly one string literal and is handled
# separately. Extending either set is the only way to widen the language.
ALLOWED_FUNCTION_IDENTIFIERS = frozenset({"tostring"})
ALLOWED_PREDICATE_FUNCTION = "has"

# Upper bound on filter length. The longest filter observed in the deployed corpus is well
# under 200 characters; the cap keeps tokenizing linear in a bounded input.
MAX_FILTER_LENGTH = 512

# Upper bound on nesting so a pathological filter cannot exhaust the parser stack.
MAX_DEPTH = 32

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER_RE = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_STRING_ESCAPES = frozenset('"\\/bfnrtu')


class PolicyError(Exception):
    """The filter is outside the allowed grammar. Guards must fail closed."""


class PolicyEvaluationError(Exception):
    """The filter is allowed but jq could not evaluate it against this header."""


@lru_cache(maxsize=256)
def _compile(source):
    """
    Compile a filter once and reuse it.

    Compiling costs about 1.1 ms while evaluating a compiled program costs about 0.008 ms, so
    compiling per request would dominate the content app's guard cost. The cached object is an
    immutable compiled program; each ``input_value`` call gets its own evaluation state.
    """
    return jq.compile(f"{JQ_PRELUDE} {source}", args=JQ_ARGS)


def evaluate_policy_filter(source, header_json):
    """
    Evaluate ``source`` against ``header_json`` under the restricted policy.

    Args:
        source (str): the guard's ``jq_filter``.
        header_json (object): the decoded ``x-rh-identity`` document.

    Returns:
        object: the value jq produced for the filter.

    Raises:
        PolicyError: the filter is not valid under this policy.
        PolicyEvaluationError: jq could not evaluate the filter (missing path, wrong type, ...).
    """
    validate_filter(source)

    try:
        return _compile(source).input_value(header_json).first()
    except StopIteration as exc:
        # The filter produced an empty stream: deny rather than leak an unhandled exception.
        raise PolicyEvaluationError(_("The filter produced no value.")) from exc
    except Exception as exc:
        # jq's error type varies across jq/py-jq versions, so deny on anything it raises.
        raise PolicyEvaluationError(_("The filter could not be evaluated.")) from exc


def evaluate_unrestricted_filter(source, header_json):
    """
    Evaluate ``source`` as pulpcore did before CVE-2026-123084, for the deprecated setting.

    ``ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT`` is
    an operator escape hatch: while it is on, the serializer accepts any filter, so the content
    app has to accept any filter too. Routing those through :func:`evaluate_policy_filter`
    would reject them and deny requests the operator explicitly allowed.

    Raises:
        PolicyEvaluationError: jq could not evaluate the filter.
    """
    try:
        return _compile(source).input_value(header_json).first()
    except StopIteration as exc:
        raise PolicyEvaluationError(_("The filter produced no value.")) from exc
    except Exception as exc:
        raise PolicyEvaluationError(_("The filter could not be evaluated.")) from exc


def is_allowed_filter(source, check_compiles=True):
    """
    Return whether ``source`` is valid under this policy.

    Args:
        source (str): the filter to check.
        check_compiles (bool): require jq to parse the filter too. The grammar is stricter
            than jq but the two are not identical, so this defaults to on: a filter the grammar
            accepts but jq rejects would deny every request forever once stored.
    """
    try:
        validate_filter(source)
    except PolicyError:
        return False
    if not check_compiles:
        return True
    try:
        _compile(source)
    except Exception:
        return False
    return True


def validate_filter(source):
    """
    Validate ``source`` against the restricted grammar.

    Raises:
        PolicyError: if the filter uses any construct outside the grammar.
    """
    if not isinstance(source, str):
        raise PolicyError(_("The jq filter must be a string."))
    if not source:
        raise PolicyError(_("The jq filter must not be empty."))
    if len(source) > MAX_FILTER_LENGTH:
        raise PolicyError(_("The jq filter is longer than %(max)s characters.") % {"max": MAX_FILTER_LENGTH})

    parser = _Parser(_tokenize(source))
    parser.parse()
    return True


def _tokenize(source):
    """
    Split ``source`` into ``(kind, value)`` tokens.

    This is a scanner, not a validator: it only has to be precise about where tokens end so
    the parser can reject anything unexpected.
    """
    tokens = []
    index = 0
    length = len(source)

    while index < length:
        char = source[index]

        if char in " \t":
            index += 1
            continue

        if source.startswith("==", index) or source.startswith("!=", index):
            tokens.append((source[index : index + 2], None))
            index += 2
            continue

        if source.startswith("//", index):
            tokens.append(("//", None))
            index += 2
            continue

        if char == "." or char in "[](),|":
            token, index = _scan_punctuation(source, index)
            tokens.append(token)
            continue

        if char == '"':
            value, index = _scan_string(source, index)
            tokens.append(("STRING", value))
            continue

        match = _NUMBER_RE.match(source, index)
        if match and match.group() is not None and char.isdigit():
            tokens.append(("NUMBER", match.group()))
            index = match.end()
            continue

        match = _IDENT_RE.match(source, index)
        if match:
            tokens.append(("IDENT", match.group()))
            index = match.end()
            continue

        raise PolicyError(_("Unexpected character %(char)r in jq filter.") % {"char": char})

    return tokens


def _scan_punctuation(source, index):
    """
    Scan a path segment or a single punctuation character at ``index``.

    A segment is emitted as one token together with its leading dot, so whitespace cannot split
    ``.identity`` into ``.`` and ``identity``: ``. identity`` is a jq syntax error while
    ``.identity`` is a path.
    """
    if source[index] == ".":
        match = _IDENT_RE.match(source, index + 1)
        if match:
            return ("SEGMENT", match.group()), match.end()
        return (".", None), index + 1
    return (source[index], None), index + 1


def _scan_string(source, index):
    """Scan a jq string literal starting at ``index`` and return its raw body."""
    start = index
    index += 1

    while index < len(source):
        char = source[index]

        if char == "\\":
            escape = source[index + 1 : index + 2]
            if escape == "(":
                # String interpolation runs an arbitrary program; never allow it.
                raise PolicyError(_("String interpolation is not allowed in jq filters."))
            if escape not in _STRING_ESCAPES:
                raise PolicyError(_("Unsupported escape sequence in jq filter string."))
            if escape == "u":
                # A \u escape needs exactly four hex digits; accepting anything else stores a
                # filter the API accepts but jq cannot compile.
                digits = source[index + 2 : index + 6]
                if len(digits) != 4 or any(char not in string.hexdigits for char in digits):
                    raise PolicyError(_("Invalid \\u escape in jq filter string."))
                index += 6
                continue
            index += 2
            continue

        if char == '"':
            return source[start + 1 : index], index + 1

        if char in "\x00":
            # jq embeds the filter in a C string, so a literal NUL truncates it and compilation
            # fails. Other control characters do compile, so only NUL is rejected here.
            raise PolicyError(_("A NUL byte is not allowed in jq filter strings."))

        if char in "\r\n":
            raise PolicyError(_("Line breaks are not allowed in jq filter strings."))

        index += 1

    raise PolicyError(_("Unterminated string in jq filter."))


class _Parser:
    """Recursive-descent parser for the grammar in the module docstring."""

    def __init__(self, tokens):
        self.tokens = tokens
        self.position = 0
        self.depth = 0

    def parse(self):
        self._expression()
        if self.position != len(self.tokens):
            raise PolicyError(_("Unexpected trailing content in jq filter."))

    def _peek(self):
        if self.position < len(self.tokens):
            return self.tokens[self.position]
        return (None, None)

    def _advance(self):
        token = self._peek()
        self.position += 1
        return token

    def _expect(self, kind):
        token = self._advance()
        if token[0] != kind:
            raise PolicyError(_("Expected %(expected)r in jq filter.") % {"expected": kind})
        return token

    def _enter(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise PolicyError(_("The jq filter is nested too deeply."))

    def _leave(self):
        self.depth -= 1

    # expr := pipe
    def _expression(self):
        self._enter()
        self._pipe()
        self._leave()

    def _pipe(self):
        self._alternative()
        while self._peek()[0] == "|":
            self._advance()
            self._alternative()

    def _alternative(self):
        self._comparison()
        while self._peek()[0] == "//":
            self._advance()
            self._comparison()

    def _comparison(self):
        self._term()
        if self._peek()[0] in ("==", "!="):
            self._advance()
            self._term()

    def _term(self):
        kind, value = self._peek()

        if kind == "IDENT" and value == "if":
            self._conditional()
        elif kind == "(":
            self._parenthesised()
        elif kind == "[":
            self._array()
        elif kind == "SEGMENT":
            self._path()
        elif kind == ".":
            self._advance()
        elif kind == "IDENT" and value == ALLOWED_PREDICATE_FUNCTION:
            self._has_predicate(value)
        elif kind == "IDENT":
            self._literal_identifier(value)
        elif kind in ("STRING", "NUMBER"):
            self._advance()
        else:
            raise PolicyError(_("Unsupported jq filter construct %(token)r.") % {"token": value or kind})

    def _has_predicate(self, value):
        """
        Parse ``has("key")``.

        A deployed guard on a public domain uses ``has("identity") | tostring`` to assert that
        the identity document carries an ``identity`` key. It is bounded: one string literal
        argument, no recursion, and jq only raises when the input is not an object, which the
        evaluator turns into a denial.
        """
        self._advance()
        self._expect("(")
        self._expect("STRING")
        self._expect(")")

    def _literal_identifier(self, value):
        if value not in LITERAL_IDENTIFIERS and value not in ALLOWED_FUNCTION_IDENTIFIERS:
            raise PolicyError(_("Unsupported jq filter construct %(token)r.") % {"token": value})
        self._advance()

    def _conditional(self):
        self._advance()
        self._expression()
        self._expect_identifier("then")
        self._expression()
        self._expect_identifier("else")
        self._expression()
        self._expect_identifier("end")

    def _parenthesised(self):
        self._advance()
        self._expression()
        self._expect(")")

    def _array(self):
        # Elements are restricted to scalars (a keyed path or a literal). Allowing a bare '.'
        # or a nested array would let '[.,.,.]' chains multiply the output: 14 stages of
        # '[.,.,.] | ... | tostring' already produce 28 MB from a 122-character filter, and a
        # longer filter inside the length cap exhausts the content app's memory.
        self._advance()
        if self._peek()[0] != "]":
            self._scalar()
            while self._peek()[0] == ",":
                self._advance()
                self._scalar()
        self._expect("]")

    def _scalar(self):
        kind, value = self._peek()
        if kind == "SEGMENT":
            self._path()
        elif kind in ("STRING", "NUMBER") or (kind == "IDENT" and value in LITERAL_IDENTIFIERS):
            self._advance()
        else:
            raise PolicyError(_("Array elements must be object paths or literals in jq filters."))

    def _path(self):
        # Any identifier is a valid key, including words that are keywords in other positions:
        # jq accepts .if, .then and .end as field names, and so does pulpcore's dotted-path
        # regex, so rejecting them would only make this grammar narrower than the code it
        # replaces.
        self._expect("SEGMENT")
        while self._peek()[0] == "SEGMENT":
            self._expect("SEGMENT")

    def _expect_identifier(self, expected):
        kind, value = self._advance()
        if kind != "IDENT" or value != expected:
            raise PolicyError(_("Expected %(expected)r in jq filter.") % {"expected": expected})
