CONTENT_ORIGIN = "http://localhost:24816"
CONTENT_PATH_PREFIX = "/api/pulp-content/"
PYPI_PATH_PREFIX = "/api/pypi/"
PYPI_API_HOSTNAME = "http://localhost:24817"
DOMAIN_ENABLED = True
API_ROOT = "/api/pulp/"
SECRET_KEY = "dev-secret-key-not-for-production"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "pulp",
        "USER": "pulp",
        "PASSWORD": "",
        "HOST": "localhost",
        "PORT": "5432",
    }
}

DATABASE_ROUTERS = ["pulp_service.app.database_router.ContentReplicaRouter"]

REDIS_URL = "redis://localhost:6379/0"
CACHE_ENABLED = True
WORKER_TYPE = "redis"

MEDIA_ROOT = "/var/lib/pulp/media/"
DEFAULT_FILE_STORAGE = "pulpcore.app.models.storage.FileSystem"
WORKING_DIRECTORY = "/var/lib/pulp/tmp/"

ALLOWED_CONTENT_CHECKSUMS = ["sha224", "sha256", "sha384", "sha512"]

TOKEN_AUTH_DISABLED = True

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.RemoteUserBackend",
    "django.contrib.auth.backends.ModelBackend",
    "pulpcore.backends.ObjectRolePermissionBackend",
    "pulp_service.app.authentication.RHSamlAuthentication",
]

REST_FRAMEWORK__DEFAULT_AUTHENTICATION_CLASSES = (
    "rest_framework.authentication.BasicAuthentication",
    "rest_framework.authentication.SessionAuthentication",
    "pulp_service.app.authentication.RHServiceAccountCertAuthentication",
    "pulp_service.app.authentication.RHTermsBasedRegistryAuthentication",
)

REST_FRAMEWORK__DEFAULT_PERMISSION_CLASSES = (
    "pulp_service.app.access_policy.PulpServiceAccessPolicy",
)

AUTHENTICATION_JSON_HEADER = "HTTP_X_RH_IDENTITY"
AUTHENTICATION_JSON_HEADER_JQ_FILTER = ".identity.user.username"

ATTESTATION_VERIFICATION_KEYS = {"default": "/etc/pki/attestation/test-key.pem"}

DOMAIN_ACCESS_POLICIES = {
    "lightwell": {
        "readonly_group": "Lightwell-ReadOnly",
        "subscription_feature": "lightwell-network",
        "subscription_endpoints": ["/api/v3/content/"],
    },
}

# A/B experiment framework (PULP-3162): enabled in the dev container so the
# functional tests can drive both arms through the dial endpoint. Production
# and stage keep the clowdapp defaults (disabled, cap 0).
PYPI_SIMPLE_AB_ENABLED = True
PYPI_SIMPLE_AB_CAP = 1.0
PYPI_SIMPLE_AB_REVISION = "dev"
EXPERIMENT_DIAL_TOKEN = "dev-dial-token"
