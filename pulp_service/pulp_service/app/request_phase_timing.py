"""Time DRF request phases into the WSGI environ for the access log.

``APIView.initial`` runs DRF's ``perform_authentication``,
``check_permissions`` and ``check_throttles``: the per-request cost every API
call pays before any view code runs. This module wraps ``initial`` from
``PulpServicePluginAppConfig.ready()`` (the same startup-override pattern as
``header_content_guard_overrides``) and stamps its duration into
``request.META["X-DRF-INITIAL-MS"]``, which the gunicorn access log format
prints with a ``%({X-DRF-INITIAL-MS}e)s`` token. The value never leaves the
server: no response header is set, so clients see no difference.

Together with ``PhaseTimingMiddleware``'s ``X-PRE-VIEW-MS`` (WSGI entry to
view entry, middleware stack including domain resolution), the two numbers
split every logged request into middleware / auth / view body.

Wrapping a method DRF owns is a maintenance obligation: a DRF upgrade that
changes ``initial`` keeps this wrapper working (it delegates to the real
method), but new work added around it in subclasses' ``initial`` overrides
outside ``super().initial()`` is not measured.
"""

import time
from contextlib import suppress

_original_initial = None


def _timed_initial(self, request, *args, **kwargs):
    start = time.perf_counter()
    try:
        return _original_initial(self, request, *args, **kwargs)
    finally:
        with suppress(Exception):
            elapsed_ms = (time.perf_counter() - start) * 1000
            # DRF's Request has no __setattr__ override and no __slots__; META
            # resolves through __getattr__ to the underlying HttpRequest.META,
            # which is the WSGI environ dict the access log reads.
            request.META["X-DRF-INITIAL-MS"] = f"{elapsed_ms:.1f}"


def apply_request_phase_timing():
    """Wrap APIView.initial once with the timing collector."""
    global _original_initial
    if _original_initial is not None:
        return
    from rest_framework.views import APIView

    _original_initial = APIView.initial
    APIView.initial = _timed_initial
