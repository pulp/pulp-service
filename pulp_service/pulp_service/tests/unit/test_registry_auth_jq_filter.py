import jq
import pytest

from pulp_service.app.authentication import RHTermsBasedRegistryAuthentication

SERVICE_ACCOUNT = {"username": "service-account-123-456", "client_id": "789", "user_id": "000"}


def username_for(identity):
    """Username RHTermsBasedRegistryAuthentication derives from an identity, or None to fall through."""
    return jq.compile(RHTermsBasedRegistryAuthentication.jq_filter).input_value({"identity": identity}).first()


@pytest.mark.parametrize(
    "identity, expected",
    [
        pytest.param(
            {"org_id": "321", "type": "User", "user": {"username": "jane@example.com"}},
            "321|jane@example.com",
            id="user",
        ),
        pytest.param({"user": {"username": "jane"}}, "|jane", id="user-without-org"),
        pytest.param(
            {
                "auth_type": "registry-auth",
                "type": "ServiceAccount",
                "org_id": "321",
                "internal": {"org_id": "321"},
                "service_account": SERVICE_ACCOUNT,
            },
            "321|service-account-123-456",
            id="service-access-token",
        ),
        pytest.param(
            {"auth_type": "jwt-auth", "type": "ServiceAccount", "org_id": "321", "service_account": SERVICE_ACCOUNT},
            "321|service-account-123-456",
            id="jwt-service-account",
        ),
        pytest.param(
            {"type": "ServiceAccount", "service_account": {"username": "service-account-1"}},
            "|service-account-1",
            id="service-account-without-org",
        ),
        pytest.param(
            {"type": "ServiceAccount", "org_id": "321", "service_account": {"client_id": "789"}},
            None,
            id="service-account-without-username",
        ),
        pytest.param(
            {
                "org_id": "321",
                "type": "ServiceAccount",
                "user": {"username": "jane"},
                "service_account": {"username": "service-account-1"},
            },
            "321|jane",
            id="user-block-wins",
        ),
        pytest.param({"x509": {"subject_dn": "CN=foo"}}, None, id="x509"),
        pytest.param(
            {"type": "ServiceAccount", "org_id": "321", "service_account": {"username": ""}},
            None,
            id="service-account-blank-username",
        ),
        pytest.param(
            {"type": "ServiceAccount", "org_id": "321", "service_account": {"username": 123}},
            None,
            id="service-account-non-string-username",
        ),
    ],
)
def test_registry_auth_username(identity, expected):
    assert username_for(identity) == expected
