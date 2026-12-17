"""Evaluate a content guard's ``jq_filter``.

pulpcore 3.124.0 (CVE-2026-123084) stopped evaluating arbitrary jq in
``HeaderContentGuard.permit()``. ``pulp_service.app.jq_filter_policy`` provides the restricted
grammar that keeps the deployed filters working, and this module is the guard-facing layer on
top of it: dotted-path resolution, constant string literals, the operator escape hatch, and the
mapping from evaluation failures to denials.

It is deliberately separate from ``header_content_guard_overrides``, which monkey-patches
pulpcore at startup. The functions here are the policy, not the patch: guard models and
serializers import them directly, so removing the override layer later (if upstream restores the
behaviour) does not touch the guard code.
"""

import json
import logging
import re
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
