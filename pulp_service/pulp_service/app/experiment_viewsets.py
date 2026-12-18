"""Experiment dial endpoint (PULP-3162).

The dial endpoint is the one write-shaped control surface of the A/B framework:
it stores the candidate probability in Redis, clamped by the cap and latched
after a drop to zero. It can only ever shrink an experiment or hold it steady
below its cap:

- a value above the cap is refused outright;
- while the experiment is latched, any value above the stored dial is refused,
  so raising the dial after an emergency drop requires a person to clear the
  latch first (DELETE, same token);
- storing 0 latches the experiment.

The cap itself lives in environment variables defined in app-interface, which
this endpoint never writes. Authentication is a shared per-environment token
compared against ``settings.EXPERIMENT_DIAL_TOKEN``; with the token unset every
write is refused, so the endpoint fails closed.
"""

import logging

from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from pulp_service.app import experiments
from pulp_service.app.experiments import DIAL_REDIS_KEY, LATCH_REDIS_KEY

_logger = logging.getLogger(__name__)

KNOWN_EXPERIMENTS = ("PULP-3162",)


class ExperimentDialView(APIView):
    """Read and steer the experiment dial for one experiment.

    GET /api/pulp/experiments/dial/?exp_id=PULP-3162
    PUT /api/pulp/experiments/dial/ {"exp_id": "...", "probability": 0.25}
    DELETE /api/pulp/experiments/dial/?exp_id=PULP-3162  (clear the latch)
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def _authorized(self, request):
        token = settings.EXPERIMENT_DIAL_TOKEN
        supplied = request.headers.get("X-Experiment-Dial-Token", "")
        return bool(token) and supplied == token

    def _state(self, exp_id):
        redis = experiments._redis()
        dial = None
        latched = False
        if redis is not None:
            try:
                dial = experiments._parse_probability(redis.hget(DIAL_REDIS_KEY, exp_id))
                latched = bool(redis.hget(LATCH_REDIS_KEY, exp_id))
            except Exception:  # report the fail-closed state
                dial = None
                latched = False
        return {
            "exp_id": exp_id,
            "dial": dial,
            "latched": latched,
            "cap": experiments._parse_probability(getattr(settings, "PYPI_SIMPLE_AB_CAP", 0.0)),
            "enabled": bool(getattr(settings, "PYPI_SIMPLE_AB_ENABLED", False)),
            "effective_probability": experiments.effective_probability(exp_id),
        }

    def _redis_or_503(self):
        redis = experiments._redis()
        return redis, (
            None
            if redis is not None
            else Response({"error": "redis unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        )

    def _current_dial(self, redis, exp_id):
        """Return ``(current, latched, error_response)``; the response is set on any failure."""
        try:
            current = experiments._parse_probability(redis.hget(DIAL_REDIS_KEY, exp_id))
            latched = bool(redis.hget(LATCH_REDIS_KEY, exp_id))
        except Exception:
            return None, None, Response({"error": "redis unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return current, latched, None

    @extend_schema(summary="Read the experiment dial state", responses={200: dict})
    def get(self, request):
        exp_id = request.query_params.get("exp_id")
        if exp_id not in KNOWN_EXPERIMENTS:
            return Response({"error": "unknown experiment"}, status=status.HTTP_404_NOT_FOUND)
        return Response(self._state(exp_id))

    @extend_schema(summary="Set the experiment dial (shrink or hold below the cap only)")
    def put(self, request):
        if not self._authorized(request):
            return Response({"error": "invalid dial token"}, status=status.HTTP_403_FORBIDDEN)
        error = self._validate_put(request)
        if error is not None:
            return error
        return self._store_dial(request)

    def _validate_put(self, request):
        """Refuse writes the endpoint must never accept; None means the payload is valid."""
        exp_id = request.data.get("exp_id")
        if exp_id not in KNOWN_EXPERIMENTS:
            return Response({"error": "unknown experiment"}, status=status.HTTP_404_NOT_FOUND)
        probability = experiments._parse_probability(request.data.get("probability"))
        if probability is None:
            return Response(
                {"error": "probability must be a number in [0, 1]"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        cap = experiments._parse_probability(getattr(settings, "PYPI_SIMPLE_AB_CAP", 0.0))
        if cap is None or probability > cap:
            return Response(
                {"error": f"probability {probability} is above the cap {cap}"},
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        request._experiment_put = (exp_id, probability)
        return None

    def _store_dial(self, request):
        exp_id, probability = request._experiment_put
        redis, error = self._redis_or_503()
        if error is not None:
            return error
        current, latched, error = self._current_dial(redis, exp_id)
        if error is not None:
            return error
        if current is not None and probability > current and latched:
            return Response(
                {"error": "experiment is latched at 0; a person must clear the latch to raise it"},
                status=status.HTTP_409_CONFLICT,
            )
        if current is not None and probability > current and current == 0.0:
            # A stored 0 always latches; without the latch flag the stored value
            # predates the framework, treat it as latched anyway.
            return Response(
                {"error": "dial is at 0; a person must clear the latch to raise it"},
                status=status.HTTP_409_CONFLICT,
            )
        try:
            redis.hset(DIAL_REDIS_KEY, exp_id, str(probability))
            if probability == 0.0:
                redis.hset(LATCH_REDIS_KEY, exp_id, "1")
        except Exception:
            return Response({"error": "redis unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        _logger.info("experiment dial set: exp_id=%s probability=%s (from %s)", exp_id, probability, current)
        return Response(self._state(exp_id))

    @extend_schema(summary="Clear the experiment latch (a person's reset)")
    def delete(self, request):
        if not self._authorized(request):
            return Response({"error": "invalid dial token"}, status=status.HTTP_403_FORBIDDEN)
        exp_id = request.query_params.get("exp_id")
        if exp_id not in KNOWN_EXPERIMENTS:
            return Response({"error": "unknown experiment"}, status=status.HTTP_404_NOT_FOUND)
        redis, error = self._redis_or_503()
        if error is not None:
            return error
        try:
            redis.hdel(LATCH_REDIS_KEY, exp_id)
        except Exception:
            return Response({"error": "redis unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        _logger.info("experiment latch cleared: exp_id=%s", exp_id)
        return Response(self._state(exp_id))
