"""
Functional tests for the task profiling configuration CRUD REST API (PULP-2862).

Everything is exercised through the real REST API using the generated pulp_service
bindings as the admin user (assumes S3 storage; no mocks, no storage writes). The
tests cover full CRUD plus every validation rule (happy path and rejection).

NOTE: binding method/body signatures are confirmed in-container during implementation.
"""

import uuid
from urllib.parse import urljoin

import pytest
import requests

from pulpcore.client.pulp_service import ApiException

# A real, importable/dispatchable task in the deployment (see pulp_service.app.tasks.util).
VALID_TASK_NAME = "pulp_service.app.tasks.util.no_op_task"


@pytest.fixture(scope="session")
def task_profiling_config_api(service_bindings):
    """Task Profiling Config API fixture."""
    return service_bindings.TaskProfilingConfigApi


def _config_body(repository_href, **overrides):
    body = {
        "name": str(uuid.uuid4()),
        "repository": repository_href,
        "task_name": VALID_TASK_NAME,
        "probability": 0.5,
        "profilers": ["memory"],
    }
    body.update(overrides)
    return body


@pytest.fixture
def repository_href(rpm_repository_api, gen_object_with_cleanup):
    """A valid repository pulp_href to reference from a profiling configuration."""
    repo = gen_object_with_cleanup(rpm_repository_api, {"name": str(uuid.uuid4())})
    return repo.pulp_href


def test_crud_lifecycle(task_profiling_config_api, gen_object_with_cleanup, repository_href):
    """create -> retrieve -> list -> update -> partial_update -> delete."""
    # create
    config = gen_object_with_cleanup(task_profiling_config_api, _config_body(repository_href))
    assert config.task_name == VALID_TASK_NAME
    assert config.probability == 0.5
    assert config.profilers == ["memory"]

    # retrieve
    fetched = task_profiling_config_api.read(config.pulp_href)
    assert fetched.pulp_href == config.pulp_href

    # list
    listed = task_profiling_config_api.list()
    assert any(c.pulp_href == config.pulp_href for c in listed.results)

    # full update
    updated = task_profiling_config_api.update(
        config.pulp_href,
        _config_body(repository_href, name=config.name, probability=1.0, profilers=["memray", "pyinstrument"]),
    )
    assert updated.probability == 1.0
    assert sorted(updated.profilers) == ["memray", "pyinstrument"]

    # partial update
    patched = task_profiling_config_api.partial_update(config.pulp_href, {"probability": 0.0})
    assert patched.probability == 0.0

    # delete
    task_profiling_config_api.delete(config.pulp_href)
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.read(config.pulp_href)
    assert ctx.value.status == 404


def test_name_required_and_unique(task_profiling_config_api, gen_object_with_cleanup, repository_href):
    # unique: a second config with the same name is rejected
    first = gen_object_with_cleanup(task_profiling_config_api, _config_body(repository_href))
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, name=first.name))
    assert ctx.value.status == 400
    assert "name" in ctx.value.body

    # required / non-empty
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, name=""))
    assert ctx.value.status == 400
    assert "name" in ctx.value.body


def test_repository_must_resolve(task_profiling_config_api):
    bogus = "/api/pulp/default/api/v3/repositories/rpm/rpm/00000000-0000-0000-0000-000000000000/"
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(bogus))
    assert ctx.value.status == 400
    assert "repository" in ctx.value.body


def test_task_name_must_be_dispatchable(task_profiling_config_api, repository_href):
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, task_name="not.a.real.task"))
    assert ctx.value.status == 400
    assert "task_name" in ctx.value.body


@pytest.mark.parametrize("bad_probability", [-0.1, 1.1, 2.0])
def test_probability_out_of_range(task_profiling_config_api, repository_href, bad_probability):
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, probability=bad_probability))
    assert ctx.value.status == 400
    assert "probability" in ctx.value.body


def test_profilers_rules(task_profiling_config_api, repository_href):
    # empty list rejected
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, profilers=[]))
    assert ctx.value.status == 400
    assert "profilers" in ctx.value.body

    # unknown profiler rejected
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, profilers=["memory", "bogus"]))
    assert ctx.value.status == 400
    assert "profilers" in ctx.value.body

    # duplicates rejected
    with pytest.raises(ApiException) as ctx:
        task_profiling_config_api.create(_config_body(repository_href, profilers=["memory", "memory"]))
    assert ctx.value.status == 400
    assert "profilers" in ctx.value.body


@pytest.mark.parametrize("bad_probability", [True, False, "NaN", "Infinity"])
def test_probability_rejects_non_numeric(bindings_cfg, repository_href, bad_probability):
    """Booleans and non-finite values must be rejected with a 400 naming the field.

    Sent as raw JSON because the generated bindings coerce a boolean to a float client-side
    before it ever reaches the server, which would mask the server-side rejection.
    """
    body = {
        "name": str(uuid.uuid4()),
        "repository": repository_href,
        "task_name": VALID_TASK_NAME,
        "probability": bad_probability,
        "profilers": ["memory"],
    }
    url = urljoin(bindings_cfg.host, "/api/pulp/default/api/v3/task_profiling_config/")
    resp = requests.post(url, json=body, auth=(bindings_cfg.username, bindings_cfg.password), timeout=30)
    assert resp.status_code == 400
    assert "probability" in resp.text
