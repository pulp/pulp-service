import json

import requests

from pulp_npm.tests.functional.constants import NPM_FIXTURE_URL


# @pytest.mark.xfail
# Do NOT request pulpcore's delete_orphans_pre fixture here: it dispatches an
# orphan cleanup with orphan_protection_time=0 against the shared deployment,
# and content that other parallel suites are still using would be swept away
# mid-test. Nothing in this test depends on a pre-cleaned env.
def test_artifact_size_header_on_pull_through_cache(npm_remote_factory, npm_distribution_factory, http_get):
    """Test that a pull-through distro can be installed from."""
    remote = npm_remote_factory(url=NPM_FIXTURE_URL)
    distro = npm_distribution_factory(remote=remote.pulp_href)
    package = "react"

    package_metadata = json.loads(http_get(f"{distro.base_url}{package}"))
    assert package_metadata["name"] == package

    latest_package_version = package_metadata["dist-tags"]["latest"]
    latest_package_metadata = package_metadata["versions"][latest_package_version]
    package_filename = latest_package_metadata["dist"]["tarball"].removeprefix(NPM_FIXTURE_URL)

    response = requests.get(f"{distro.base_url}{package_filename}")

    assert response.headers.get("X-PULP-ARTIFACT-SIZE")
