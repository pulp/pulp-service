"""A/B experiment framework for hosted Pulp (PULP-3162).

Fail-closed by construction: the effective candidate probability is 0 unless
the experiment is enabled, the dial value parses, the cap parses, and the
experiment is not latched; any lookup or parse failure also yields 0, so a
broken dial can never quietly undo an emergency drop.

The dial value and the latch persist in the existing Redis instance Pulp
already runs (the same one backing the content cache and task locks), through
``pulpcore.app.redis_connection.get_redis_connection``. The enable flag, cap
and revision live in environment variables defined in app-interface:

- ``PULP_PYPI_SIMPLE_AB_ENABLED`` (default false)
- ``PULP_PYPI_SIMPLE_AB_CAP`` (default 0.0)
- ``PULP_PYPI_SIMPLE_AB_REVISION`` (default "")

Experiment records are JSON log lines on the ``pulp.experiment`` logger, which
the platform ships to CloudWatch Logs. Dispatch records carry the variant
chosen per request; outcome records carry the request result. They never carry
request paths, customer domain names, or tenant or org ids.
"""

import hashlib
import json
import logging

from django.conf import settings
from django_guid import get_guid

logger = logging.getLogger("pulp.experiment")

DIAL_REDIS_KEY = "PULP_EXPERIMENT_DIAL"
LATCH_REDIS_KEY = "PULP_EXPERIMENT_LATCH"

PYPI_SIMPLE_EXPERIMENT = "PULP-3162"


def _redis():
    try:
        from pulpcore.app.redis_connection import get_redis_connection

        return get_redis_connection()
    except Exception:  # any failure means "no dial available"
        return None


def _parse_probability(value):
    """Return a float in [0, 1], or None when the value is unusable."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not 0 <= parsed <= 1:
        return None
    return parsed


def _dial_and_latch(exp_id):
    """Return ``(dial, latched)`` from Redis, failing closed as ``(None, True)``.

    A latched experiment and a missing or unparseable dial all mean the same
    thing to the caller: probability 0.
    """
    redis = _redis()
    if redis is None:
        return None, True
    try:
        latched = bool(redis.hget(LATCH_REDIS_KEY, exp_id))
        dial = _parse_probability(redis.hget(DIAL_REDIS_KEY, exp_id))
    except Exception:  # a lookup failure must fail closed
        return None, True
    return dial, latched


def effective_probability(exp_id):
    """Compute the fail-closed effective candidate probability for one experiment."""
    if not getattr(settings, "PYPI_SIMPLE_AB_ENABLED", False):
        return 0.0
    cap = _parse_probability(getattr(settings, "PYPI_SIMPLE_AB_CAP", 0.0))
    dial, latched = _dial_and_latch(exp_id)
    if cap is None or dial is None or latched:
        return 0.0
    return min(dial, cap)


def dispatch(_request, exp_id, *, page_key):
    """Pick the variant for one request and emit the dispatch record.

    Returns "A" or "B". Assignment is per page, not per request: the variant is
    a stable hash of ``page_key`` (the request path the caller passes), so
    every request for one page gets the same arm and the arms never read or
    delete each other's cache entries. When the effective probability is 0
    (experiment off, dial 0, cap 0, latch set, or any lookup failure) no record
    is emitted and "A" is returned, so a disabled experiment costs one settings
    lookup and nothing else. ``page_key`` is only ever hashed, never logged.
    The request argument is part of the dispatch-site contract but is not
    used: the correlation id comes from the request context.
    """
    probability = effective_probability(exp_id)
    if probability == 0.0:
        return "A"
    digest = hashlib.sha256(page_key.encode("utf-8")).digest()
    score = int.from_bytes(digest[:8], "big") / float(1 << 64)
    variant = "B" if score < probability else "A"
    logger.info(
        json.dumps(
            {
                "event": "ab_experiment_dispatch",
                "exp_id": exp_id,
                "variant": variant,
                "probability": probability,
                "revision": getattr(settings, "PYPI_SIMPLE_AB_REVISION", ""),
                "correlation_id": get_guid(),
            }
        )
    )
    return variant


def record_outcome(exp_id, variant, outcome, *, duration_ms=None, status_code=None, cache=None):
    """Emit one outcome record for a dispatched request.

    ``outcome`` is "success" or an error type name; ``cache`` is the
    X-PULP-CACHE header value ("HIT"/"MISS") when the view was cache-wrapped.
    """
    logger.info(
        json.dumps(
            {
                "event": "ab_experiment_outcome",
                "exp_id": exp_id,
                "variant": variant,
                "outcome": outcome,
                "duration_ms": duration_ms,
                "status_code": status_code,
                "cache": cache,
                "revision": getattr(settings, "PYPI_SIMPLE_AB_REVISION", ""),
                "correlation_id": get_guid(),
            }
        )
    )
