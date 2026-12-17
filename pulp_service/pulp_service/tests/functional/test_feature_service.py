import os
from uuid import uuid4

import pytest
import requests

from pulpcore.client.pulp_rpm import RpmRepositorySyncURL
from pulpcore.client.pulp_service import ServiceFeatureContentGuard

from pulp_service.tests.functional.constants import (
    CONTENT_GUARD_FEATURES,
    CONTENT_GUARD_FEATURES_NOT_SUBSCRIBED,
    CONTENT_GUARD_FILTER,
    CONTENT_GUARD_HEADER_NAME,
    CONTENT_GUARD_HEADER_VALUE,
)


@pytest.fixture
def configure_guarded_content(
    add_to_cleanup,
    monitor_task,
    rpm_repository_api,
    rpm_repository_factory,
    rpm_rpmremote_factory,
    rpm_distribution_factory,
    service_content_guards_api_client,
):
    def _configure_guarded_content(features, jq_filter=CONTENT_GUARD_FILTER):
        # create the repo and remote
        remote = rpm_rpmremote_factory()
        repo = rpm_repository_factory(autopublish=True, metadata_checksum_type="sha512")

        # create the content guard
        content_certguard = service_content_guards_api_client.create(
            service_feature_content_guard=ServiceFeatureContentGuard(
                name="test",
                header_name=CONTENT_GUARD_HEADER_NAME,
                features=features,
                jq_filter=jq_filter,
            )
        )
        add_to_cleanup(service_content_guards_api_client, content_certguard.pulp_href)

        # create the distribution
        distribution = rpm_distribution_factory(repository=repo.pulp_href, content_guard=content_certguard.pulp_href)

        # sync content
        repository_sync_data = RpmRepositorySyncURL(remote=remote.pulp_href)
        sync_response = rpm_repository_api.sync(repo.pulp_href, repository_sync_data)
        monitor_task(sync_response.task)

        return distribution

    return _configure_guarded_content


def test_forbidden_feature_service(configure_guarded_content):
    distribution = configure_guarded_content(features=CONTENT_GUARD_FEATURES_NOT_SUBSCRIBED)
    headers = {CONTENT_GUARD_HEADER_NAME: CONTENT_GUARD_HEADER_VALUE}
    url = distribution.base_url
    response = requests.get(url=url, headers=headers)

    assert response.status_code == 403


def test_entitled_feature_service(configure_guarded_content):
    distribution = configure_guarded_content(features=CONTENT_GUARD_FEATURES)
    headers = {CONTENT_GUARD_HEADER_NAME: CONTENT_GUARD_HEADER_VALUE}
    url = distribution.base_url
    response = requests.get(url=url, headers=headers)

    assert response.status_code == 200
    assert "repodata" in str(response.content)


# ---------------------------------------------------------------------------------------------
# jq_filter policy (PULP-2979)
#
# FeatureContentGuard compiles its jq_filter in the content app, so the API must refuse filters
# outside the same policy HeaderContentGuard accepts, and the content app must deny rather than
# raise when it cannot evaluate one.
# ---------------------------------------------------------------------------------------------

OUT_OF_POLICY_FILTERS = [
    pytest.param("env", id="env"),
    pytest.param("$ENV", id="dollar-env"),
    pytest.param("def f: f; f", id="recursion"),
    pytest.param("range(1000000)", id="range"),
    pytest.param('error("boom")', id="error"),
    pytest.param("1/0", id="division"),
]

# A grammar-only filter: impossible to express as a dotted path, so a request only succeeds if
# the restricted policy actually ran.
POLICY_ONLY_FILTER = 'if (.identity.org_id // "") != "" then .identity.org_id else "" end'


def _guard_body(name, jq_filter):
    return ServiceFeatureContentGuard(
        name=name,
        header_name=CONTENT_GUARD_HEADER_NAME,
        features=CONTENT_GUARD_FEATURES,
        jq_filter=jq_filter,
    )


def test_api_rejects_out_of_policy_jq_filter(service_content_guards_api_client):
    from pulpcore.client.pulp_service.exceptions import ApiException

    for param in OUT_OF_POLICY_FILTERS:
        jq_filter = param.values[0]

        with pytest.raises(ApiException) as exc_info:
            service_content_guards_api_client.create(
                service_feature_content_guard=_guard_body(f"reject-{param.id}", jq_filter)
            )

        assert exc_info.value.status == 400, jq_filter


def test_api_rejects_null_jq_filter(service_content_guards_api_client):
    # Passed as a plain dict so the request body can carry an explicit null: the generated
    # client's own pydantic model rejects None for a required, non-nullable field, so building
    # the model would fail in the test rather than at the API. sanitize_for_serialization()
    # accepts dicts, which keeps the client's URL and auth handling.
    import pulpcore.client.pulp_service.exceptions as svc_exceptions

    body = {
        "name": f"reject-null-{uuid4()}",
        "header_name": CONTENT_GUARD_HEADER_NAME,
        "features": CONTENT_GUARD_FEATURES,
        "jq_filter": None,
    }

    with pytest.raises(svc_exceptions.ApiException) as exc_info:
        service_content_guards_api_client.create(service_feature_content_guard=body)

    assert exc_info.value.status == 400
    assert "jq_filter" in str(exc_info.value.body)


def test_api_accepts_policy_only_jq_filter(add_to_cleanup, service_content_guards_api_client):
    guard = service_content_guards_api_client.create(
        service_feature_content_guard=_guard_body("policy-only", POLICY_ONLY_FILTER)
    )
    add_to_cleanup(service_content_guards_api_client, guard.pulp_href)

    assert guard.jq_filter == POLICY_ONLY_FILTER


def test_policy_only_filter_serves_content(configure_guarded_content):
    # Requires the Features Service certificate; without it every request is denied and this
    # cannot distinguish a working policy from a broken one. CI provides the certificate.
    from django.conf import settings

    cert = getattr(settings, "FEATURE_SERVICE_API_CERT_PATH", None)
    if not cert or not os.path.exists(cert):
        pytest.skip("Features Service certificate is not configured")

    distribution = configure_guarded_content(features=CONTENT_GUARD_FEATURES, jq_filter=POLICY_ONLY_FILTER)
    response = requests.get(
        url=distribution.base_url,
        headers={CONTENT_GUARD_HEADER_NAME: CONTENT_GUARD_HEADER_VALUE},
        timeout=30,
    )

    assert response.status_code == 200
    assert "repodata" in str(response.content)


@pytest.mark.parametrize(
    "header",
    [
        pytest.param("e30", id="bad-base64-padding"),
        pytest.param("é30=", id="non-ascii"),
        pytest.param("bm90IGpzb24=", id="not-json"),
    ],
)
def test_malformed_identity_denies_without_server_error(configure_guarded_content, header):
    # b64decode raises ValueError (not binascii.Error) for non-ASCII input, and a JSON decode
    # failure used to escape permit() in some paths; both must be a denial, never a 500.
    distribution = configure_guarded_content(features=CONTENT_GUARD_FEATURES)
    response = requests.get(url=distribution.base_url, headers={CONTENT_GUARD_HEADER_NAME: header}, timeout=30)

    assert response.status_code == 403, response.content[:200]
