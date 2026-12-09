import json
from base64 import b64encode
from uuid import uuid4

import pytest


@pytest.mark.usefixtures("cleanup_auth_headers")
def test_service_account_authentication_creates_domain_and_repo(
    anonymous_user,
    python_bindings,
    gen_object_with_cleanup,
    create_service_domain,
):
    """A type "ServiceAccount" identity (service access token shape) authenticates on the API."""
    client_id = str(uuid4())
    service_account_identity = {
        "identity": {
            "auth_type": "registry-auth",
            "type": "ServiceAccount",
            "org_id": "12345",
            "internal": {"org_id": "12345", "auth_time": 0, "cross_access": False},
            "service_account": {
                "username": f"service-account-{client_id}",
                "client_id": client_id,
                "user_id": str(uuid4()),
            },
        }
    }

    with anonymous_user:
        auth_header = b64encode(json.dumps(service_account_identity).encode("ascii"))

        domain_name = str(uuid4())
        domain = create_service_domain(domain_name, identity_header=auth_header)

        assert domain is not None
        assert domain.name == domain_name

        python_bindings.RepositoriesPythonApi.api_client.default_headers["x-rh-identity"] = auth_header
        repo = gen_object_with_cleanup(
            python_bindings.RepositoriesPythonApi, {"name": str(uuid4())}, pulp_domain=domain_name
        )

        assert repo is not None
