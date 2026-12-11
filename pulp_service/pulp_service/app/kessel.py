"""
Kessel client used by KesselContentGuard.

Mirrors content-sources-backend: look up the org's default workspace via RBAC v2, then ask
Kessel Inventory (v1beta2 ``Check``) whether ``redhat/<user_id>`` has ``permission`` on it.
"""

import json
import logging
import time
from functools import lru_cache
from hashlib import sha256

from django.conf import settings
from kessel.auth import OAuth2ClientCredentials, oauth2_auth_request
from kessel.inventory.v1beta2 import ClientBuilder
from kessel.inventory.v1beta2.allowed_pb2 import ALLOWED_TRUE, Allowed
from kessel.inventory.v1beta2.check_request_pb2 import CheckRequest
from kessel.rbac.v2 import fetch_default_workspace, principal_subject, workspace_resource
from requests.adapters import HTTPAdapter

from pulpcore.cache import Cache

_logger = logging.getLogger(__name__)


class KesselContentGuardCache(Cache):
    """Redis cache of Kessel decisions, shared by all content workers and pods."""

    default_base_key = "PULP_KESSEL_CONTENTGUARD_CACHE"
    # 1 hour, like FeatureContentGuard. Denials are cached too, so a newly granted permission can take
    # up to this long to apply; FeatureContentGuard dropped from 24h to 1h for exactly that reason.
    default_expires_ttl = 3600


def _cached_decision(cache, key):
    """
    Return the cached decision for ``key``, or None if there is no live entry.

    Expiry is embedded in the value and checked here because Redis applies ``expires`` to the whole hash,
    not the field (same as features_service._get_cached_result).
    """
    raw = cache.get(key)
    if not raw:
        return None
    try:
        entry = json.loads(raw)
        if entry["expires_at"] < time.time():
            # The shared hash's TTL is refreshed by every write, so drop stale fields as they're found.
            cache.delete(key)
            return None
        allowed = entry["allowed"]
    except (TypeError, ValueError, KeyError):
        return None
    # Only a real boolean counts; anything else (e.g. the string "false") is treated as a miss.
    return allowed if isinstance(allowed, bool) else None


def _cache_decision(cache, key, allowed):
    entry = {"allowed": allowed, "expires_at": time.time() + cache.default_expires_ttl}
    cache.set(key, json.dumps(entry), expires=cache.default_expires_ttl)


_TIMEOUT = 5  # seconds, for the token fetch, the RBAC lookup and the gRPC call


class _TimeoutAdapter(HTTPAdapter):
    """The SDK fetches tokens without a timeout; default one so a hung SSO can't block forever."""

    def send(self, request, **kwargs):
        kwargs["timeout"] = kwargs.get("timeout") or _TIMEOUT
        return super().send(request, **kwargs)


@lru_cache(maxsize=1)
def _credentials():
    """OAuth2 client-credentials token source. Raises when credentials are missing (fail closed)."""
    if not (settings.KESSEL_CLIENT_ID and settings.KESSEL_CLIENT_SECRET):
        raise RuntimeError("KESSEL_CLIENT_ID and KESSEL_CLIENT_SECRET must be set.")
    creds = OAuth2ClientCredentials(
        client_id=settings.KESSEL_CLIENT_ID,
        client_secret=settings.KESSEL_CLIENT_SECRET,
        token_endpoint=settings.KESSEL_TOKEN_URL,
        retry={"max_retries": 1},
    )
    # ponytail: reaches into the SDK's private OAuth2Session; drop once kessel-sdk accepts a timeout.
    creds._session.mount("https://", _TimeoutAdapter())
    creds._session.mount("http://", _TimeoutAdapter())
    return creds


@lru_cache(maxsize=1)
def _stub():
    stub, _channel = ClientBuilder(settings.KESSEL_URL).oauth2_client_authenticated(_credentials()).build()
    return stub


# Workspace ids don't change, so cache per org. lru_cache does not cache exceptions.
@lru_cache(maxsize=1024)
def _default_workspace_id(org_id):
    workspace = fetch_default_workspace(
        settings.KESSEL_RBAC_URL,
        org_id,
        auth=oauth2_auth_request(_credentials()),
        timeout=_TIMEOUT,
    )
    return workspace.id


def check_permission(org_id, user_id, permission):
    """
    Return True only if Kessel answers ALLOWED_TRUE for ``permission`` on the org's default workspace.

    Decisions (allow and deny) are cached for an hour; errors are not. Raises on any transport/config
    error; the caller decides how to fail.
    """
    key = sha256(json.dumps([org_id, user_id, permission]).encode()).hexdigest()
    # A cache problem must never change a decision: read failures are misses, write failures are skipped.
    try:
        cache = KesselContentGuardCache()
        allowed = _cached_decision(cache, key)
    except Exception as exc:
        _logger.warning("Kessel decision cache read failed, checking live: %s: %s", type(exc).__name__, exc)
        cache, allowed = None, None
    if allowed is not None:
        _logger.debug("Kessel cache HIT for %s org_id=%r user_id=%r: %s", permission, org_id, user_id, allowed)
        return allowed
    _logger.debug("Kessel cache MISS for %s org_id=%r user_id=%r", permission, org_id, user_id)
    allowed = _check_live(org_id, user_id, permission)
    if cache is not None:
        try:
            _cache_decision(cache, key, allowed)
        except Exception as exc:
            _logger.warning("Kessel decision cache write failed: %s: %s", type(exc).__name__, exc)
    return allowed


def _check_live(org_id, user_id, permission):
    """Ask RBAC for the org's default workspace, then Kessel whether the principal has ``permission`` on it."""
    # This function owns the error log for the whole call: it knows which step failed and the workspace.
    workspace_id = None
    try:
        workspace_id = _default_workspace_id(org_id)
        request = CheckRequest(
            object=workspace_resource(workspace_id),
            relation=permission,
            subject=principal_subject(user_id, "redhat"),
        )
        response = _stub().Check(request, timeout=_TIMEOUT)
    except Exception as exc:
        _logger.warning(
            "%s failed for %s org_id=%r user_id=%r workspace_id=%s: %s: %s",
            "RBAC workspace lookup" if workspace_id is None else "Kessel Check",
            permission,
            org_id,
            user_id,
            workspace_id,
            type(exc).__name__,
            exc,
        )
        raise
    allowed = response.allowed == ALLOWED_TRUE
    answer = Allowed.Name(response.allowed) if response.allowed in Allowed.values() else response.allowed
    _logger.log(
        logging.DEBUG if allowed else logging.INFO,
        "Kessel %s %s for org_id=%r user_id=%r workspace_id=%s (%s)",
        "allowed" if allowed else "denied",
        permission,
        org_id,
        user_id,
        workspace_id,
        answer,
    )
    return allowed
