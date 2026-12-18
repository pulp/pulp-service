"""Functional tests for the PULP-3162 PyPI simple page A/B experiment.

Runs against a deployment built from this branch, so the patched
``pulp_python`` SimpleView and the experiment framework are both live. The
dev container enables the experiment with a dial token; against a deployment
without it (enable off, cap 0, no token) the dial-driven tests skip and the
regression test still exercises the control arm through the patched code.

Covers the touched areas:
 - the dial endpoint's shrink-only semantics and auth,
 - arm equivalence on the simple package page: same status, same body shape,
   same headers (modulo the upstream X-PULP-CACHE HIT/MISS marker),
 - the plain simple index page (outside the experiment) keeps working.
"""

import json
import os
from base64 import b64encode
from urllib.parse import urljoin
from uuid import uuid4

import pytest
import requests

EXPERIMENT = "PULP-3162"
DIAL_TOKEN = os.environ.get("PULP_EXPERIMENT_DIAL_TOKEN", "dev-dial-token")


def _dial_url(bindings_cfg):
    return urljoin(bindings_cfg.host, "/api/pulp/experiments/dial/")


def _dial_state(bindings_cfg, exp=EXPERIMENT):
    response = requests.get(_dial_url(bindings_cfg), params={"exp_id": exp}, timeout=30)
    assert response.status_code == 200, response.text
    return response.json()


def _set_dial(bindings_cfg, probability, token=DIAL_TOKEN, exp=EXPERIMENT):
    return requests.put(
        _dial_url(bindings_cfg),
        json={"exp_id": exp, "probability": probability},
        headers={"X-Experiment-Dial-Token": token},
        timeout=30,
    )


def _clear_latch(bindings_cfg, token=DIAL_TOKEN, exp=EXPERIMENT):
    return requests.delete(
        _dial_url(bindings_cfg),
        params={"exp_id": exp},
        headers={"X-Experiment-Dial-Token": token},
        timeout=30,
    )


def _dial_ready(bindings_cfg):
    """True when the deployment enables the experiment with a usable dial."""
    if not DIAL_TOKEN:
        return False
    state = _dial_state(bindings_cfg)
    return bool(state["enabled"] and state["cap"] and state["cap"] > 0)


@pytest.fixture
def experiment_dial(bindings_cfg):
    """A clean, unlatched dial at 0; restores 0 afterwards."""
    if not _dial_ready(bindings_cfg):
        pytest.skip("experiment not enabled on this deployment (enable/cap/token unset)")
    _clear_latch(bindings_cfg)
    response = _set_dial(bindings_cfg, 0.0)
    assert response.status_code == 200, response.text
    yield
    _set_dial(bindings_cfg, 0.0)


def test_dial_endpoint_requires_token(bindings_cfg):
    response = requests.get(_dial_url(bindings_cfg), params={"exp_id": "PULP-NOPE"}, timeout=30)
    assert response.status_code == 404
    response = requests.put(
        _dial_url(bindings_cfg),
        json={"exp_id": EXPERIMENT, "probability": 0.5},
        headers={"X-Experiment-Dial-Token": "wrong-token"},
        timeout=30,
    )
    assert response.status_code == 403


@pytest.mark.usefixtures("experiment_dial")
def test_dial_is_shrink_only(bindings_cfg):
    state = _dial_state(bindings_cfg)
    # Raise within the cap is allowed while not latched.
    response = _set_dial(bindings_cfg, min(0.5, state["cap"]))
    assert response.status_code == 200, response.text
    assert response.json()["effective_probability"] == min(0.5, state["cap"])
    # A drop to zero latches.
    response = _set_dial(bindings_cfg, 0.0)
    assert response.status_code == 200
    assert response.json()["latched"] is True
    assert response.json()["effective_probability"] == 0.0
    # Raising while latched is refused; a person must clear the latch.
    response = _set_dial(bindings_cfg, 0.25)
    assert response.status_code == 409
    # Above the cap is always refused.
    response = _set_dial(bindings_cfg, state["cap"] + 0.5)
    assert response.status_code == 422
    # Clearing the latch is the person's reset, then raising works again.
    response = _clear_latch(bindings_cfg)
    assert response.status_code == 200
    assert response.json()["latched"] is False
    response = _set_dial(bindings_cfg, 0.25)
    assert response.status_code == 200
    assert response.json()["effective_probability"] == 0.25


def _fetch_package_page(api_host, domain_name, base_path, package):
    url = f"{api_host}/api/pypi/{domain_name}/{base_path}/simple/{package}/"
    response = requests.get(url, timeout=30)
    # The repository is empty, so both arms resolve the package to the same
    # deterministic 404 through the same code path.
    assert response.status_code == 404, response.text
    assert package in response.text
    return {
        "status": response.status_code,
        "body": response.text.replace(package, "<package>"),
        "cache_control": response.headers.get("Cache-Control"),
        "x_pypi_last_serial": response.headers.get("X-PyPI-Last-Serial"),
        "x_pulp_cache": response.headers.get("X-PULP-CACHE"),
    }


@pytest.mark.usefixtures("anonymous_user", "pulpcore_bindings", "experiment_dial")
def test_simple_page_arms_equivalent(
    bindings_cfg,
    python_bindings,
    gen_object_with_cleanup,
    create_service_domain,
):
    """The A and B arms return the same status, body shape and headers."""
    identity = {
        "identity": {
            "org_id": 6230112,
            "user": {"username": f"pulp-simple-exp-{uuid4().hex[:8]}"},
        }
    }
    auth_header = b64encode(bytes(json.dumps(identity), "ascii"))
    domain_name = f"public-{uuid4()}"
    create_service_domain(domain_name, identity_header=auth_header)

    python_bindings.RepositoriesPythonApi.api_client.default_headers["x-rh-identity"] = auth_header
    repo = gen_object_with_cleanup(
        python_bindings.RepositoriesPythonApi, {"name": str(uuid4())}, pulp_domain=domain_name
    )
    python_bindings.DistributionsPypiApi.api_client.default_headers["x-rh-identity"] = auth_header
    base_path = str(uuid4())
    gen_object_with_cleanup(
        python_bindings.DistributionsPypiApi,
        {"name": str(uuid4()), "base_path": base_path, "repository": repo.pulp_href},
        pulp_domain=domain_name,
    )
    api_host = python_bindings.DistributionsPypiApi.api_client.configuration.host

    # The index page (outside the experiment) keeps working through the patched view.
    response = requests.get(f"{api_host}/api/pypi/{domain_name}/{base_path}/simple/", timeout=30)
    assert response.status_code == 200, response.text

    # Control arm: dial 0 means every dispatched request is A.
    _set_dial(bindings_cfg, 0.0)
    arm_a = _fetch_package_page(api_host, domain_name, base_path, f"exp-a-{uuid4().hex[:8]}")
    assert arm_a["x_pulp_cache"] == "MISS"

    # Candidate arm: dial at the cap means every dispatched request is B.
    _set_dial(bindings_cfg, _dial_state(bindings_cfg)["cap"])
    arm_b = _fetch_package_page(api_host, domain_name, base_path, f"exp-b-{uuid4().hex[:8]}")
    assert arm_b["x_pulp_cache"] == "MISS"

    assert arm_a["status"] == arm_b["status"]
    assert arm_a["body"] == arm_b["body"]
    assert arm_a["cache_control"] == arm_b["cache_control"]
    assert arm_a["x_pypi_last_serial"] == arm_b["x_pypi_last_serial"]


@pytest.mark.usefixtures("bindings_cfg", "anonymous_user", "pulpcore_bindings")
def test_simple_page_control_arm_regression(
    python_bindings,
    gen_object_with_cleanup,
    create_service_domain,
):
    """With the experiment disabled the simple pages behave exactly as before."""
    identity = {
        "identity": {
            "org_id": 6230112,
            "user": {"username": f"pulp-simple-ctl-{uuid4().hex[:8]}"},
        }
    }
    auth_header = b64encode(bytes(json.dumps(identity), "ascii"))
    domain_name = f"public-{uuid4()}"
    create_service_domain(domain_name, identity_header=auth_header)

    python_bindings.RepositoriesPythonApi.api_client.default_headers["x-rh-identity"] = auth_header
    repo = gen_object_with_cleanup(
        python_bindings.RepositoriesPythonApi, {"name": str(uuid4())}, pulp_domain=domain_name
    )
    python_bindings.DistributionsPypiApi.api_client.default_headers["x-rh-identity"] = auth_header
    base_path = str(uuid4())
    gen_object_with_cleanup(
        python_bindings.DistributionsPypiApi,
        {"name": str(uuid4()), "base_path": base_path, "repository": repo.pulp_href},
        pulp_domain=domain_name,
    )
    api_host = python_bindings.DistributionsPypiApi.api_client.configuration.host

    index_url = f"{api_host}/api/pypi/{domain_name}/{base_path}/simple/"
    first = requests.get(index_url, timeout=30)
    assert first.status_code == 200
    second = requests.get(index_url, timeout=30)
    assert second.status_code == 200
    assert second.headers.get("X-PULP-CACHE") == "HIT"
