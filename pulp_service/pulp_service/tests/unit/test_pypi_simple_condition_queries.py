"""The PyPI simple page condition callbacks must share one resolution.

Django's condition decorator (wrapping SimpleView.list behind cache_control)
calls the last-modified and etag callbacks unconditionally on every request.
Upstream pulp_python has each callback resolve the distribution and repository
version independently, so a conditional request pays that resolution twice --
once per callback -- before the decorator answers with a 304. Patch
0090-Memoize-simple-page-repo-version-resolution memoizes the resolution on
the request object (both callbacks receive the same DRF Request instance, the
one DRF's dispatch created; verified against the Django 5.2 condition
decorator and DRF dispatch sources).

These tests run the full in-process stack (Django middleware, URL resolution,
DRF dispatch, pulp_python view) against the real test database and count the
distribution lookups in the captured SQL. Two code paths resolve the
distribution by base_path on a conditional request:

1. PulpServiceAccessPolicy._check_pypi_safe_method_access reads view.distribution
   during DRF's initial(), before the condition decorator runs. One query,
   independent of the patch.
2. The condition callbacks themselves. Without the patch each callback resolves
   independently (two queries); with the patch the shared request memo makes it
   one query.

So the patched request resolves exactly 2 times, the unpatched one 3 times,
and the count assertion fails without the patch.
"""

from hashlib import sha256
from uuid import uuid4

import pytest
from django.conf import settings
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from pulp_python.app.models import PythonDistribution, PythonRepository

pytestmark = pytest.mark.django_db


def _simple_url(base_path):
    """URL of a distribution's simple index page, respecting the domain URL mode."""
    prefix = settings.PYPI_PATH_PREFIX.strip("/")
    if settings.DOMAIN_ENABLED:
        return f"/{prefix}/default/{base_path}/simple/"
    return f"/{prefix}/{base_path}/simple/"


def _distribution_resolution_queries(captured):
    """Queries in the capture that look up a Distribution by base_path.

    This is the get_distribution() fingerprint: select_related over
    repository/publication/remote, so the SQL names core_distribution and
    filters on base_path. It matches both resolvers on the conditional path:
    PulpServiceAccessPolicy's view.distribution read during DRF initial(),
    and the condition callbacks' _get_repo_version(). Domain middleware and
    DRF authentication do not query core_distribution by base_path.
    """
    return [q for q in captured.captured_queries if '"core_distribution"' in q["sql"] and '"base_path"' in q["sql"]]


def _make_distro():
    base_path = f"cond-{uuid4().hex[:12]}"
    repo = PythonRepository.objects.create(name=base_path)
    PythonDistribution.objects.create(name=base_path, base_path=base_path, repository=repo)
    return base_path, repo


def test_condition_callbacks_resolve_the_repo_version_once():
    """A 304 pays the condition-callback resolution once, not once per callback.

    Expected 2: one PulpServiceAccessPolicy resolution during DRF initial()
    plus one memoized condition-callback resolution. Without the patch the
    two callbacks each resolve, giving 3.
    """
    base_path, _repo = _make_distro()
    client = Client()
    url = _simple_url(base_path)

    # Unconditional request: 200, and the ETag to make the next one conditional.
    first = client.get(url)
    assert first.status_code == 200, first.status_code
    etag = first.headers["ETag"]

    # Conditional request: the condition decorator answers 304 before the
    # PythonApiCache-wrapped view body runs, so only the callbacks resolve.
    with CaptureQueriesContext(connection) as captured:
        second = client.get(url, HTTP_IF_NONE_MATCH=etag)
    assert second.status_code == 304, second.status_code

    resolution_queries = _distribution_resolution_queries(captured)
    assert len(resolution_queries) == 2, (
        "the conditional simple-page request resolved the distribution "
        f"{len(resolution_queries)} times (expected exactly 2: one access "
        "policy read during DRF initial(), one memoized condition callback "
        f"resolution): {[q['sql'][:120] for q in resolution_queries]}"
    )


def test_etag_and_last_modified_values_are_unchanged():
    """The memoized resolution yields the same ETag and Last-Modified as before."""
    base_path, repo = _make_distro()
    client = Client()

    response = client.get(_simple_url(base_path))
    assert response.status_code == 200, response.status_code

    repo_ver = repo.latest_version()
    raw = f"{repo_ver.number}:{repo_ver.pulp_created.isoformat()}"
    expected_etag = f'"{sha256(raw.encode()).hexdigest()[:16]}"'
    assert response.headers["ETag"] == expected_etag
    assert "Last-Modified" in response.headers
