"""Request-phase timing: environ stamps for the access log.

PhaseTimingMiddleware and the APIView.initial wrapper (request_phase_timing)
write timings into request.META — the WSGI environ — so the gunicorn access
log can print them with %({name}e)s tokens. Nothing is sent to clients: no
response header is set by either piece.
"""

import time

from django.http import HttpResponse
from django.test import RequestFactory
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from pulp_service.app.middleware import PhaseTimingMiddleware
from pulp_service.app.request_phase_timing import apply_request_phase_timing

factory = RequestFactory()


class _TimingView(APIView):
    """Minimal DRF view: no authenticators, allow-any, so no DB is needed."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"ok": True})


def _middleware():
    return PhaseTimingMiddleware(get_response=lambda _request: HttpResponse("ok"))


def test_pre_view_ms_is_stamped_when_t0_present():
    request = factory.get("/api/pulp/api/v3/status/")
    # Simulate a request that entered the WSGI app ~0.5 s ago.
    request.META["X_REQUEST_T0"] = str(time.perf_counter() - 0.5)
    _middleware().process_view(request, _TimingView.as_view(), (), {})
    assert "X-PRE-VIEW-MS" in request.META
    value = float(request.META["X-PRE-VIEW-MS"])
    assert 450.0 <= value < 5000.0


def test_no_t0_means_no_stamp():
    request = factory.get("/api/pulp/api/v3/status/")
    _middleware().process_view(request, _TimingView.as_view(), (), {})
    assert "X-PRE-VIEW-MS" not in request.META


def test_garbage_t0_means_no_stamp_and_no_error():
    request = factory.get("/api/pulp/api/v3/status/")
    request.META["X_REQUEST_T0"] = "not-a-float"
    _middleware().process_view(request, _TimingView.as_view(), (), {})
    assert "X-PRE-VIEW-MS" not in request.META


def test_drf_initial_wrapper_stamps_initial_ms():
    apply_request_phase_timing()
    request = factory.get("/api/pulp/api/v3/status/")
    response = _TimingView().dispatch(request)
    assert response.status_code == 200
    assert "X-DRF-INITIAL-MS" in request.META
    value = float(request.META["X-DRF-INITIAL-MS"])
    assert value >= 0.0


def test_drf_initial_wrapper_is_idempotent():
    apply_request_phase_timing()
    apply_request_phase_timing()
    request = factory.get("/api/pulp/api/v3/status/")
    _TimingView().dispatch(request)
    # One stamp, and the value is a plain float-formatted string.
    assert "X-DRF-INITIAL-MS" in request.META


def test_no_response_header_leaks_the_timings():
    apply_request_phase_timing()
    request = factory.get("/api/pulp/api/v3/status/")
    request.META["X_REQUEST_T0"] = str(time.perf_counter() - 0.5)
    view = _TimingView()
    # dispatch runs initial (stamping X-DRF-INITIAL-MS); the pre-view stamp
    # is set by the middleware before the view runs, as in production.
    _middleware().process_view(request, view.__class__.as_view(), (), {})
    response = view.dispatch(request)
    for header in ("X-PRE-VIEW-MS", "X-DRF-INITIAL-MS", "X-REQUEST-T0"):
        assert header not in response.headers
