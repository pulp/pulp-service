import ipaddress
import json
from base64 import b64decode
from functools import lru_cache

import jq
from aiohttp import web
from django.conf import settings
from frozenlist import FrozenList

from pulpcore.app.util import get_worker_name
from pulpcore.metrics import init_otel_meter
from pulpcore.plugin.content import app

from pulp_service.app.authentication import (
    RHTermsBasedRegistryAuthentication,
    TurnpikeTermsBasedRegistryAuthentication,
)


@lru_cache(maxsize=8)
def _compiled_identity_filters(configured):
    """Compile the username mappings once per configured filter value.

    Keyed on the setting so a deployment (or a test using override_settings) that changes
    AUTHENTICATION_JSON_HEADER_JQ_FILTER is honoured. Compiling at import time would capture
    whatever the value happened to be then, silently ignoring later changes.
    """
    filters = [cls.jq_filter for cls in (RHTermsBasedRegistryAuthentication, TurnpikeTermsBasedRegistryAuthentication)]
    if configured:
        filters.append(configured)
    return tuple(jq.compile(identity_filter) for identity_filter in filters)


def _identity_filters():
    """Compile the username mappings of every identity shape this deployment accepts.

    The registry identities map to ``"<org_id>|<username>"`` and the deployment configured JSON
    header filter (a service account token) maps to a bare username, exactly as each shape is
    resolved to a Pulp user elsewhere.
    """
    return _compiled_identity_filters(getattr(settings, "AUTHENTICATION_JSON_HEADER_JQ_FILTER", None))


def _is_valid_ip(ip_str):
    """
    Validate that a string is a valid IPv4 or IPv6 address.

    Returns True if valid, False otherwise.
    """
    try:
        ipaddress.ip_address(ip_str.strip())
        return True
    except ValueError:
        return False


class HeadersWithModifiedXForwardedFor:
    """
    Wrapper around aiohttp headers that returns modified X-Forwarded-For.

    This allows us to prepend True-Client-IP to X-Forwarded-For without
    modifying the immutable headers object or using private APIs.
    """

    def __init__(self, original_headers, modified_xff):
        self._original = original_headers
        self._modified_xff = modified_xff

    def get(self, key, default=None):
        if key.lower() == "x-forwarded-for":
            return self._modified_xff
        return self._original.get(key, default)

    def __getitem__(self, key):
        if key.lower() == "x-forwarded-for":
            return self._modified_xff
        return self._original[key]

    def __contains__(self, key):
        return key in self._original

    def __iter__(self):
        return iter(self._original)

    def __len__(self):
        return len(self._original)

    def getall(self, key, default=None):
        if key.lower() == "x-forwarded-for":
            return [self._modified_xff]
        return self._original.getall(key, default)

    def getone(self, key):
        if key.lower() == "x-forwarded-for":
            return self._modified_xff
        return self._original.getone(key)

    def keys(self):
        return self._original.keys()

    def values(self):
        return self._original.values()

    def items(self):
        return self._original.items()


@web.middleware
async def add_true_client_ip_to_forwarded_for(request, handler):
    """
    Prepends True-Client-IP header value to X-Forwarded-For for logging.

    Akamai CDN sends the original client IP in True-Client-IP header.
    This middleware adds it to the beginning of X-Forwarded-For chain
    so it appears in access logs without changing the log format.

    Validates True-Client-IP is a valid IP address before using it.
    """
    true_client_ip = request.headers.get("True-Client-IP")
    if true_client_ip and _is_valid_ip(true_client_ip):
        x_forwarded_for = request.headers.get("X-Forwarded-For", "")
        if x_forwarded_for:
            # Prepend True-Client-IP to existing X-Forwarded-For chain
            modified_xff = f"{true_client_ip.strip()}, {x_forwarded_for}"
        else:
            # Set X-Forwarded-For to True-Client-IP if it doesn't exist
            modified_xff = true_client_ip.strip()

        # Replace request.headers with wrapper that returns modified X-Forwarded-For
        request._cache["headers"] = HeadersWithModifiedXForwardedFor(request.headers, modified_xff)

    return await handler(request)


def _username_from_identity(identity, identity_filter):
    """Apply one compiled identity filter, returning the username it yields or ``None``."""
    try:
        value = identity_filter.input_value(identity).first()
    except Exception:
        # A filter that does not apply to this identity shape yields nothing.
        return None
    if not isinstance(value, str):
        return None
    # The filters yield "<org_id>|<username>"; a value without a username is not an identity.
    if not value.rsplit("|", 1)[-1].strip():
        return None
    return value


def npm_whoami_username(request):
    """
    Report the Red Hat identity of a content request, for the npm ``/-/whoami`` endpoint.

    The content app is authorised by a content guard reading the ``X-RH-IDENTITY`` header that
    nsgw injects after authenticating the caller; DRF authentication never sees that header, so
    ``request["user"]`` is anonymous and pulp_npm's default resolver cannot name the caller.
    This resolver reads the same header the guard trusts, using the username mapping of the
    authentication classes, and reports it without touching the database.

    Returns:
        str or None: ``"<org_id>|<username>"``, or ``None`` when the request carries no usable
            identity (missing, malformed, or an entitlement certificate, which has no username).
    """
    rh_identity_header = request.headers.get("x-rh-identity")
    if not rh_identity_header:
        return None

    try:
        identity = json.loads(b64decode(rh_identity_header))
    except Exception:
        return None

    for identity_filter in _identity_filters():
        username = _username_from_identity(identity, identity_filter)
        if username:
            return username

    return None


def _set_org_id_header(request, response):
    """Extract org_id from x-rh-identity and set it on the response header."""
    rh_identity_header = request.headers.get("x-rh-identity")
    if not rh_identity_header:
        return

    try:
        identity = json.loads(b64decode(rh_identity_header))
    except Exception:
        return
    if not isinstance(identity, dict):
        return

    # non-entitlement certs (x509, SAML) have a different structure without identity.org_id
    if "identity" in identity and "org_id" in identity["identity"]:
        response.headers["X-RH-ORG-ID"] = identity["identity"]["org_id"]


@web.middleware
async def add_rh_org_id_resp_header(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        _set_org_id_header(request, exc)
        return exc

    _set_org_id_header(request, response)
    return response


def track_active_connections(counter):
    """Return aiohttp middleware that tracks in-flight HTTP connections."""

    @web.middleware
    async def middleware(request, handler):
        worker_attributes = {"worker.name": get_worker_name()}
        counter.add(1, attributes=worker_attributes)
        try:
            return await handler(request)
        finally:
            counter.add(-1, attributes=worker_attributes)

    return middleware


if settings.OTEL_ENABLED:
    _content_meter = init_otel_meter("pulp-content")
    _active_connections_counter = _content_meter.create_up_down_counter(
        name="content.active_connections",
        description="Tracks the number of active/concurrent HTTP connections",
        unit="1",
    )
    _active_connections_middlewares = [track_active_connections(_active_connections_counter)]
else:
    _active_connections_middlewares = []


app._middlewares = FrozenList(
    [
        add_true_client_ip_to_forwarded_for,
        add_rh_org_id_resp_header,
        *_active_connections_middlewares,
        *app.middlewares,
    ]
)


async def healthz(_request):
    """
    Content app liveness/readiness endpoint (Clowder convention).

    Returns 200 from a serving aiohttp worker without touching the database,
    the cache, or object storage, so DB latency can never fail or slow it.
    """
    return web.Response(text="OK")


app.add_routes([web.get("/healthz", healthz)])
