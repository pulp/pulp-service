import cProfile
import ipaddress
import logging
import marshal
import tempfile
import time
from contextlib import suppress
from contextvars import ContextVar

from django.contrib.auth import login
from django.db import IntegrityError
from django.utils.deprecation import MiddlewareMixin

from pulpcore.app.util import get_worker_name
from pulpcore.metrics import init_otel_meter
from pulpcore.plugin.models import Artifact
from pulpcore.plugin.util import get_artifact_url

from pulp_service.app.authentication import RHSamlAuthentication

_logger = logging.getLogger(__name__)
repository_name_var = ContextVar("repository_name")
x_quay_auth_var = ContextVar("x_quay_auth")
x_task_diagnostics_var = ContextVar("x_profile_task")
request_path_var = ContextVar("request_path", default=None)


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


class ProfilerMiddleware(MiddlewareMixin):
    """
    Simple profile middleware to profile django views. To run it, add
    x-profile-request header to the request.

    This is adapted from an example found here:
    https://github.com/omarish/django-cprofile-middleware/blob/master/django_cprofile_middleware/middleware.py
    """

    PROFILER_REQUEST_ATTR_NAME = "_django_cprofile_middleware_profiler"

    def can(self, request):
        return "HTTP_X_PROFILE_REQUEST" in request.META

    def process_view(self, request, callback, callback_args, callback_kwargs):
        if self.can(request):
            profiler = cProfile.Profile()
            setattr(request, self.PROFILER_REQUEST_ATTR_NAME, profiler)
            args = (request, *callback_args)
            try:
                return profiler.runcall(callback, *args, **callback_kwargs)
            except Exception:
                # we want the process_exception middleware to fire
                # https://code.djangoproject.com/ticket/12250
                return None
        return None

    def process_response(self, request, response):
        if hasattr(request, self.PROFILER_REQUEST_ATTR_NAME):
            profiler = getattr(request, self.PROFILER_REQUEST_ATTR_NAME)
            profiler.create_stats()

            output = marshal.dumps(profiler.stats)

            with tempfile.NamedTemporaryFile(delete=False) as temp_file:
                temp_file.write(output)
                temp_file.flush()
                artifact = Artifact.init_and_validate(temp_file.name)
                with suppress(IntegrityError):
                    artifact.save()
                _logger.info("Profile data URL: %s", get_artifact_url(artifact))

        return response


class TrueClientIPMiddleware(MiddlewareMixin):
    """
    Prepends True-Client-IP header value to X-Forwarded-For for logging.

    Akamai CDN sends the original client IP in True-Client-IP header.
    This middleware adds it to the beginning of X-Forwarded-For chain
    so it appears in access logs without changing the log format.

    Validates True-Client-IP is a valid IP address before using it.
    """

    def process_view(self, request, *args, **kwargs):
        true_client_ip = request.META.get("HTTP_TRUE_CLIENT_IP")
        if true_client_ip and _is_valid_ip(true_client_ip):
            x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
            if x_forwarded_for:
                # Prepend True-Client-IP to existing X-Forwarded-For chain
                request.META["HTTP_X_FORWARDED_FOR"] = f"{true_client_ip.strip()}, {x_forwarded_for}"
            else:
                # Set X-Forwarded-For to True-Client-IP if it doesn't exist
                request.META["HTTP_X_FORWARDED_FOR"] = true_client_ip.strip()


class RhEdgeHostMiddleware(MiddlewareMixin):
    def process_view(self, request, *args, **kwargs):
        if "HTTP_X_RH_EDGE_HOST" in request.META and request.META["HTTP_X_RH_EDGE_HOST"] is not None:
            request.META["HTTP_X_FORWARDED_HOST"] = request.META["HTTP_X_RH_EDGE_HOST"]


class RHSamlAuthHeaderMiddleware(MiddlewareMixin):
    def process_view(self, request, *args, **kwargs):
        if "/pulp-mgmt/" in request.path and "HTTP_X_RH_IDENTITY" in request.META:
            _logger.debug("%s", request.META["HTTP_X_RH_IDENTITY"])

            # Authenticate user using RHSamlAuthentication backend
            if not request.user.is_authenticated:
                backend = RHSamlAuthentication()
                user, _ = backend.authenticate(request)

                if user:
                    login(request, user, backend="pulp_service.app.authentication.RHSamlAuthentication")
                    request.session.modified = True
                    # Update request.user for the current request
                    request.user = user
                    _logger.info("User %s authenticated for pulp-mgmt", user.username)
                else:
                    _logger.warning("Failed to authenticate user from RH Identity header")


class RequestPathMiddleware(MiddlewareMixin):
    """
    Middleware to store the request path in a context variable.

    This allows signals to access the request path when processing model changes.
    """

    def process_view(self, request, *args, **kwargs):
        request_path_var.set(request.get_full_path())

    def process_response(self, request, response):
        request_path_var.set(None)
        return response

    def process_exception(self, request, exception):
        request_path_var.set(None)


class ActiveConnectionsMetricMiddleware(MiddlewareMixin):
    """
    Middleware to track the number of active/concurrent HTTP connections to the API.

    This middleware increments an UpDownCounter when a request enters and decrements it
    when the request completes, providing a real-time gauge of in-flight requests.
    """

    def __init__(self, get_response):
        self.meter = init_otel_meter("pulp-api")
        self.active_connections_counter = self.meter.create_up_down_counter(
            name="api.active_connections",
            description="Tracks the number of active/concurrent HTTP connections",
            unit="1",
        )
        self.get_response = get_response

    def __call__(self, request):
        # Increment active connections counter
        worker_attributes = {"worker.name": get_worker_name()}
        self.active_connections_counter.add(1, attributes=worker_attributes)

        try:
            return self.get_response(request)
        finally:
            # Decrement active connections counter
            self.active_connections_counter.add(-1, attributes=worker_attributes)


class PhaseTimingMiddleware(MiddlewareMixin):
    """
    Middleware to stamp request-phase timings into the WSGI environ for the
    gunicorn access log.

    The access log format prints these with %({name}e)s tokens; WSGIRequest.META
    is the same environ dict gunicorn reads after the response returns, so a
    value written here reaches the log line without ever leaving the server
    (no response headers, no client-visible change):

    - X-PRE-VIEW-MS, written here in process_view: time from WSGI entry
      (X_REQUEST_T0, stamped by images/assets/log_middleware.py) to view
      entry. Covers the middleware stack including pulpcore's domain
      resolution and URL resolution. This middleware is appended after the
      pulpcore defaults, so its process_view runs after DomainMiddleware's.
    - X-DRF-INITIAL-MS, written by the APIView.initial wrapper in
      pulp_service.app.request_phase_timing: DRF authentication, permissions
      and throttles, which run inside the view dispatch after pre-view.

    The remainder (total request time minus these two) is the view body.
    """

    def process_view(self, request, view_func, view_args, view_kwargs):
        t0 = request.META.get("X_REQUEST_T0")
        if t0 is None:
            return
        with suppress(Exception):
            elapsed_ms = (time.perf_counter() - float(t0)) * 1000
            request.META["X-PRE-VIEW-MS"] = f"{elapsed_ms:.1f}"
