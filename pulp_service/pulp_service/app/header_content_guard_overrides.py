"""Replace pulpcore's ``HeaderContentGuard`` jq handling at startup.

pulpcore 3.124.0 (CVE-2026-123084) stopped evaluating arbitrary ``jq_filter`` values in
``HeaderContentGuard.permit()``. Only simple dotted paths survive that restriction, which
breaks guards that are already deployed and cannot be rewritten (see
``pulp_service.app.jq_filter_policy``).

This module overrides the method from ``PulpServicePluginAppConfig.ready()`` instead of
carrying a build-time patch against pulpcore. Everything is a method replacement on the
existing model class: no new model, no proxy model, no migration, no change to
``pulp_type`` or to the ``ContentGuard`` model map, so ``ContentGuard.cast()``, the
serializers, the viewsets and the ``default_content_guard`` foreign key are untouched.

Overriding a method that pulpcore owns is a maintenance obligation: if upstream changes
``permit()``, this copy silently wins. ``tests/unit/test_header_content_guard_overrides.py``
pins the behaviour that matters.
"""

import json
import logging
import re
from base64 import b64decode
from binascii import Error as Base64DecodeError
from functools import reduce
from gettext import gettext as _

from django.conf import settings

from pulpcore.app.serializers import RegexValidator

from pulp_service.app.jq_filter_policy import (
    PolicyError,
    PolicyEvaluationError,
    evaluate_policy_filter,
    evaluate_unrestricted_filter,
    is_allowed_filter,
)
from pulp_service.exceptions import AuthenticationError

_logger = logging.getLogger(__name__)

# A jq program that is the constant empty string, or any other single string literal with no
# escapes or interpolation. It ignores the header content, so a guard using it only asserts that
# the header is present. Unescaped control characters are excluded because they cannot appear in
# a valid JSON string literal.
CONSTANT_STRING_JQ_FILTER_RE = re.compile(r'"[^"\\\x00-\x1f]*"')

# The dotted-path form that pulpcore evaluates without jq.
JSON_PATH_RE = re.compile(r"(?:\.\w+)+", flags=re.ASCII)

# Upstream's serializer restriction, reused so a rejected filter reports the same error.
JQ_PATH_VALIDATOR = RegexValidator(r"(?:\.\w+)+", flags=re.ASCII)


def constant_string_jq_filter_value(value):
    """Return the literal content of a constant string-literal filter, or ``None``."""
    if value is not None and CONSTANT_STRING_JQ_FILTER_RE.fullmatch(value):
        return value[1:-1]
    return None


def _resolve_dotted_path(source, header_json):
    path = source.lstrip(".").split(".")
    return reduce(lambda node, key: node[key], path, header_json)


def _insecure_jq_enabled():
    return settings.ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT


def evaluate_guard_filter(guard, header_decoded_content):
    """
    Apply ``guard.jq_filter`` to the decoded header, or fail closed.

    Shared by every guard type that evaluates a ``jq_filter``, so ``HeaderContentGuard`` and
    ``FeatureContentGuard`` cannot drift apart in what they accept or how they fail.
    """
    try:
        header_json = json.loads(header_decoded_content)

        if _insecure_jq_enabled():
            # The deprecated setting is an operator escape hatch: validate_jq_filter() accepts
            # any filter while it is on, so evaluate any filter here too. Restricting this
            # path would deny requests the operator explicitly allowed.
            try:
                return evaluate_unrestricted_filter(guard.jq_filter, header_json)
            except PolicyEvaluationError as exc:
                _logger.debug(
                    "Access not allowed - jq filter could not be evaluated. Guard %s (%s).",
                    guard.name,
                    guard.pulp_id,
                )
                raise PermissionError(_("Access denied.")) from exc

        if JSON_PATH_RE.fullmatch(guard.jq_filter):
            return _resolve_dotted_path(guard.jq_filter, header_json)

        constant_value = constant_string_jq_filter_value(guard.jq_filter)
        if constant_value is not None:
            return constant_value

        return _evaluate_policy_filter(guard, header_json)
    except (TypeError, KeyError, ValueError, StopIteration, RecursionError) as exc:
        _logger.debug("Access not allowed - Invalid JSON or Path not found.")
        raise PermissionError(_("Access denied.")) from exc


def _evaluate_policy_filter(guard, header_json):
    try:
        if _insecure_jq_enabled():  # pragma: no cover - handled by _evaluate_filter
            return evaluate_unrestricted_filter(guard.jq_filter, header_json)
        return evaluate_policy_filter(guard.jq_filter, header_json)
    except PolicyEvaluationError as exc:
        _logger.debug(
            "Access not allowed - jq filter could not be evaluated. Guard %s (%s).",
            guard.name,
            guard.pulp_id,
        )
        raise PermissionError(_("Access denied.")) from exc
    except PolicyError as exc:
        _logger.warning(
            "Using 'jq_filter' is only allowed with simple paths or the restricted jq policy "
            "on this installation. Guard %s (%s) was rejected.",
            guard.name,
            guard.pulp_id,
        )
        raise PermissionError(_("ContentGuard misconfigured.")) from exc


def permit(self, request):
    """
    Replacement for ``pulpcore.app.models.HeaderContentGuard.permit``.

    Accepts, in order: dotted paths (native pulpcore behaviour), constant string literals and
    filters inside the restricted jq policy. Anything else keeps failing closed with
    ``ContentGuard misconfigured.`` A filter that is allowed but cannot be evaluated against
    this header denies with ``Access denied.`` rather than escaping as a server error.
    """
    header_content = request.headers.get(self.header_name)
    if not header_content:
        # Distinguish "you must authenticate" from "you are not allowed". A missing
        # ``x-rh-identity`` header means the caller has not identified itself, so raise
        # AuthenticationError: pulpcore.content.handler turns that into 401 with a
        # ``WWW-Authenticate: Basic`` challenge, and clients retry with credentials. Any other
        # guard header (for example ``X-Pulp-VPN-Verified``) carries no credential, so its
        # absence is an ordinary authorization denial and stays a 403.
        #
        # This reproduces patch 0078, which edits this same method. The override replaces the
        # method wholesale, so 0078's publication.py hunk no longer has any effect and the
        # behaviour has to live here. If 0078's semantics change, update this block too.
        if self.header_name.casefold() == "x-rh-identity":
            _logger.info("Authentication required. Header %s not found.", self.header_name)
            raise AuthenticationError(_("Authentication required."))

        _logger.debug("Access not allowed. Header %s not found.", self.header_name)
        raise PermissionError(_("Access denied."))

    try:
        header_decoded_content = b64decode(header_content)
    except (Base64DecodeError, ValueError) as exc:
        # binascii.Error covers bad padding; ValueError covers non-ASCII input, which
        # b64decode rejects before decoding. Both must deny rather than escape as a 500.
        _logger.debug("Access not allowed - Header content is not Base64 encoded.")
        raise PermissionError(_("Access denied.")) from exc

    if self.jq_filter:
        header_value = evaluate_guard_filter(self, header_decoded_content)
    else:
        try:
            header_value = header_decoded_content.decode("utf8")
        except UnicodeDecodeError as exc:
            _logger.debug("Access not allowed - Header content is not UTF-8 encoded.")
            raise PermissionError(_("Access denied.")) from exc

    if header_value != self.header_value:
        _logger.debug("Access not allowed - Wrong header value.")
        raise PermissionError(_("Access denied."))


def validate_jq_filter(self, value):  # noqa: ARG001 - bound as a serializer method
    """
    Replacement for ``pulpcore.app.serializers.HeaderContentGuardSerializer.validate_jq_filter``.

    Accepts the same filters ``permit()`` accepts, so the API cannot store a guard the content
    app would reject. Returns ``value`` like the upstream validator.
    """
    if (
        value is not None
        and not is_allowed_filter(value, check_compiles=True)
        and not settings.ALLOW_INSECURE_HEADER_CONTENT_GUARD_JQ_PROCESSING_AND_FORFEIT_ALL_COMMUNITY_SUPPORT
    ):
        JQ_PATH_VALIDATOR(value)
    return value


def apply_header_content_guard_overrides():
    """Idempotent: safe to call once per process at plugin startup."""
    from pulpcore.app.models import HeaderContentGuard
    from pulpcore.app.serializers import HeaderContentGuardSerializer

    HeaderContentGuard.permit = permit
    HeaderContentGuardSerializer.validate_jq_filter = validate_jq_filter
    _logger.debug("pulp_service replaced HeaderContentGuard.permit and HeaderContentGuardSerializer.validate_jq_filter")
