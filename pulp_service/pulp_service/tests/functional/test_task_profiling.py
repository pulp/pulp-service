"""
Functional tests for config-driven task profiling (PULP-2863).

These exercise the pulpcore patch that makes the task-execution path consult
``TaskProfilingConfig`` records: when a task matching a config's ``task_name`` and one of its
reserved repositories runs, and the config's ``probability`` is met, the configured profilers run
and produce retrievable profile artifacts — the same output as the ``X-Task-Diagnostics`` header.

A File repository ``modify`` is used as the repo-reserving task: it dispatches
``pulpcore.app.tasks.repository.add_and_remove`` with the repository as an exclusive resource and
completes immediately. ``pyinstrument`` is used as the profiler (available on the workers;
``memory``/``psutil`` is not installed in CI images).
"""

import time
import uuid

import pytest

from pulpcore.client.pulp_file import ApiClient as FileApiClient
from pulpcore.client.pulp_file import RepositoriesFileApi, RepositoryAddRemoveContent

# The task a File repository `modify` dispatches; it reserves the repository.
MODIFY_TASK_NAME = "pulpcore.app.tasks.repository.add_and_remove"
PROFILER = "pyinstrument"

# Profiling wraps task execution: pulpcore sets the task to COMPLETED *inside* the profiled
# function, then saves the profile artifact and creates the ProfileArtifact row after it returns
# (see pulpcore.tasking._util._pyinstrument_diagnostic_decorator). So `monitor_task` can return
# before the artifact is persisted — the gap is sub-millisecond with local storage but widens to
# seconds when artifacts upload to S3. Poll the endpoint until the artifact appears instead of
# reading it once.
PROFILE_ARTIFACTS_TIMEOUT = 60


def _wait_for_profile_artifacts(pulpcore_bindings, task_href, timeout=PROFILE_ARTIFACTS_TIMEOUT):
    """Poll profile_artifacts until it reports at least one URL, or the timeout elapses.

    Returns the last response either way, so a timeout surfaces as the caller's own assertion.
    """
    deadline = time.monotonic() + timeout
    while True:
        artifacts = pulpcore_bindings.TasksApi.profile_artifacts(task_href)
        if artifacts.urls or time.monotonic() >= deadline:
            return artifacts
        time.sleep(1)


@pytest.fixture(scope="session")
def task_profiling_config_api(service_bindings):
    return service_bindings.TaskProfilingConfigApi


@pytest.fixture(scope="session")
def file_repository_api(_api_client_set, bindings_cfg):
    api_client = FileApiClient(bindings_cfg)
    _api_client_set.add(api_client)
    yield RepositoriesFileApi(api_client)
    _api_client_set.remove(api_client)


@pytest.fixture
def file_repo(file_repository_api, gen_object_with_cleanup):
    return gen_object_with_cleanup(file_repository_api, {"name": str(uuid.uuid4())})


def _modify(file_repository_api, repo_href, monitor_task):
    """Dispatch an (empty) modify on the repo and return the completed task."""
    response = file_repository_api.modify(repo_href, RepositoryAddRemoveContent())
    return monitor_task(response.task)


def test_matching_config_profiles_task(
    file_repository_api,
    file_repo,
    task_profiling_config_api,
    gen_object_with_cleanup,
    pulpcore_bindings,
    monitor_task,
):
    """A task matching an active config (probability 1.0) is profiled and artifacts are retrievable."""
    gen_object_with_cleanup(
        task_profiling_config_api,
        {
            "name": str(uuid.uuid4()),
            "repository": file_repo.pulp_href,
            "task_name": MODIFY_TASK_NAME,
            "probability": 1.0,
            "profilers": [PROFILER],
        },
    )

    task = _modify(file_repository_api, file_repo.pulp_href, monitor_task)

    artifacts = _wait_for_profile_artifacts(pulpcore_bindings, task.pulp_href)
    assert artifacts.urls, "expected profile artifacts for a task matching an active config"
    assert any(PROFILER in name for name in artifacts.urls), (
        f"expected a {PROFILER} profile artifact, got {list(artifacts.urls)}"
    )


def test_no_matching_config_no_profiling(
    file_repository_api,
    file_repo,
    pulpcore_bindings,
    monitor_task,
):
    """A task with no matching config runs with no profiling (no artifacts)."""
    task = _modify(file_repository_api, file_repo.pulp_href, monitor_task)

    artifacts = pulpcore_bindings.TasksApi.profile_artifacts(task.pulp_href)
    assert not artifacts.urls, "expected no profile artifacts without a matching config"


def test_probability_zero_not_profiled(
    file_repository_api,
    file_repo,
    task_profiling_config_api,
    gen_object_with_cleanup,
    pulpcore_bindings,
    monitor_task,
):
    """A matching config with probability 0.0 never profiles the task."""
    gen_object_with_cleanup(
        task_profiling_config_api,
        {
            "name": str(uuid.uuid4()),
            "repository": file_repo.pulp_href,
            "task_name": MODIFY_TASK_NAME,
            "probability": 0.0,
            "profilers": [PROFILER],
        },
    )

    task = _modify(file_repository_api, file_repo.pulp_href, monitor_task)

    artifacts = pulpcore_bindings.TasksApi.profile_artifacts(task.pulp_href)
    assert not artifacts.urls, "expected no profile artifacts when probability is 0.0"
