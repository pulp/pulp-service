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

import logging
from base64 import b64decode
from binascii import Error as Base64DecodeError
from gettext import gettext as _

from pulp_service.app.guard_jq import (
    constant_string_jq_filter_value,  # noqa: F401 - re-exported for existing importers
    evaluate_guard_filter,
    validate_jq_filter,
)
from pulp_service.exceptions import AuthenticationError

_logger = logging.getLogger(__name__)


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


def apply_header_content_guard_overrides():
    """Idempotent: safe to call once per process at plugin startup."""
    from pulpcore.app.models import HeaderContentGuard
    from pulpcore.app.serializers import HeaderContentGuardSerializer

    HeaderContentGuard.permit = permit
    HeaderContentGuardSerializer.validate_jq_filter = validate_jq_filter
    _logger.debug("pulp_service replaced HeaderContentGuard.permit and HeaderContentGuardSerializer.validate_jq_filter")
