import json
import logging
from gettext import gettext as _

from jsonschema import ValidationError, validate
from rest_framework import serializers

from pulpcore.app.models import Repository
from pulpcore.plugin.models import ContentGuard, PulpTemporaryFile
from pulpcore.plugin.serializers import (
    ContentGuardSerializer,
    DetailRelatedField,
    GetOrCreateSerializerMixin,
    IdentityField,
    ModelSerializer,
    RepositoryVersionRelatedField,
    ValidateFieldsMixin,
)

from pulp_service.app.constants import (
    NPM_PACKAGE_LOCK_SCHEMA,
    OSV_RH_ECOSYSTEM_CPES_LABEL,
    OSV_RH_ECOSYSTEM_LABEL,
    PYTHON_REPOSITORY_PULP_TYPE,
)
from pulp_service.app.content_view_serializers import (  # noqa: F401
    ContentViewDistributionStatusSerializer,
    ContentViewErrataSerializer,
    ContentViewModuleStreamSerializer,
    ContentViewPackageEnvironmentSerializer,
    ContentViewPackageGroupSerializer,
    ContentViewPackageNameSerializer,
    ContentViewPackageSerializer,
    ContentViewSerializer,
    ContentViewUpdateReferenceSerializer,
)
from pulp_service.app.models import (
    AndGateContentGuard,
    FeatureContentGuard,
    KesselContentGuard,
    PyPIYankMonitor,
    VulnerabilityReport,
    YankedPackageReport,
)

_logger = logging.getLogger(__name__)


class PublicDebugAuthenticationHeadersSerializer(serializers.Serializer):
    """Safe, non-sensitive diagnostics returned by the public auth debug endpoint."""

    x_rh_identity_present = serializers.BooleanField()
    x_pulp_vpn_verified = serializers.BooleanField(
        help_text="Whether the trusted X-Pulp-VPN-Verified assertion reached Pulp."
    )
    x_pulp_vpn_access_present = serializers.BooleanField()


class FeatureContentGuardSerializer(ContentGuardSerializer, GetOrCreateSerializerMixin):
    """
    A serializer for FeatureContentGuard.
    """

    features = serializers.ListField(
        child=serializers.CharField(),
        help_text=_("The list of features required to access the content."),
    )

    class Meta(ContentGuardSerializer.Meta):
        model = FeatureContentGuard
        fields = (*ContentGuardSerializer.Meta.fields, "header_name", "jq_filter", "features")


class KesselContentGuardSerializer(ContentGuardSerializer, GetOrCreateSerializerMixin):
    """
    A serializer for KesselContentGuard.
    """

    permission = serializers.CharField(
        help_text=_(
            "Kessel permission the requesting principal must have on its org's default workspace, "
            "e.g. content_sources_repository_view."
        ),
    )

    class Meta(ContentGuardSerializer.Meta):
        model = KesselContentGuard
        fields = (*ContentGuardSerializer.Meta.fields, "permission")


class AndGateContentGuardSerializer(ContentGuardSerializer, GetOrCreateSerializerMixin):
    """
    A serializer for AndGateContentGuard.
    """

    guards = DetailRelatedField(
        many=True,
        required=False,
        help_text=_("List of ContentGuards; access is permitted only if ALL of them permit."),
        view_name_pattern=r"contentguards(-.*/.*)?-detail",
        queryset=ContentGuard.objects.all(),
    )

    class Meta(ContentGuardSerializer.Meta):
        model = AndGateContentGuard
        fields = (*ContentGuardSerializer.Meta.fields, "guards")


class VulnerabilityReportSerializer(ModelSerializer):
    """
    A serializer for the VulnerabilityReport Model.
    """

    vulns = serializers.JSONField()
    pulp_href = IdentityField(view_name="vuln_report-detail")

    class Meta:
        model = VulnerabilityReport
        fields = (*ModelSerializer.Meta.fields, "vulns")


class YankedPackageReportSerializer(ModelSerializer):
    """
    A serializer for the YankedPackageReport Model.
    """

    class Meta:
        model = YankedPackageReport
        fields = ("pulp_created", "pulp_last_updated", "report", "repository_name")


class PyPIYankMonitorSerializer(ModelSerializer):
    """
    A serializer for the PyPIYankMonitor Model.
    """

    pulp_href = IdentityField(view_name="pypi_yank_monitor-detail")
    repository = DetailRelatedField(
        view_name_pattern=r"repositories(-.*/.*)-detail",
        queryset=Repository.objects.all(),
        required=False,
        allow_null=True,
    )
    repository_version = RepositoryVersionRelatedField(
        required=False,
        allow_null=True,
    )

    def validate(self, data):
        repo = data.get("repository")
        repo_version = data.get("repository_version")
        if bool(repo) == bool(repo_version):
            raise serializers.ValidationError(
                _("Exactly one of 'repository' or 'repository_version' must be specified.")
            )
        if repo and repo.pulp_type != PYTHON_REPOSITORY_PULP_TYPE:
            raise serializers.ValidationError(_("Only Python repositories can be monitored for PyPI yanking."))
        if repo_version and repo_version.repository.pulp_type != PYTHON_REPOSITORY_PULP_TYPE:
            raise serializers.ValidationError(_("Only Python repository versions can be monitored for PyPI yanking."))
        return data

    class Meta:
        model = PyPIYankMonitor
        fields = (
            *ModelSerializer.Meta.fields,
            "name",
            "description",
            "pulp_labels",
            "repository",
            "repository_version",
            "last_checked",
        )


class ContentScanSerializer(serializers.Serializer, ValidateFieldsMixin):
    """
    A serializer for package scan.
    """

    repo_version = RepositoryVersionRelatedField(
        required=False,
        allow_null=True,
        help_text=_("RepositoryVersion HREF with the packages to be checked."),
    )
    package_json = serializers.FileField(
        required=False,
        allow_null=True,
        help_text=_("package-lock.json file with the definition of dependencies to be checked."),
    )

    def validate(self, data):
        data = super().validate(data)
        if bool(repo_ver := data.get("repo_version")) == bool(pkg_json := data.get("package_json")):
            raise serializers.ValidationError(_("Exactly one of 'repo_version' or 'package_json' must be specified."))

        # no more validations needed for pkg_json
        if pkg_json:
            return data

        # for rpm repositories we need to verify the repository labels
        if repo_ver.repository.pulp_type == "rpm.rpm" and not self._validate_rpm_repo_expected_fields(
            repo_ver.repository
        ):
            raise serializers.ValidationError(
                _("Repository ecosystem not supported or does not contain the expected labels.")
            )

        return data

    def _validate_rpm_repo_expected_fields(self, repo):
        """
        verify if the label 'osv.dev ecosystem' == 'Red Hat'
        verify if len(label['osv.dev cpe']) > 0
        """
        # for now, we are only supporting 'Red Hat' for rpms
        if repo.pulp_labels.get(OSV_RH_ECOSYSTEM_LABEL) == "Red Hat" and (
            cpes := repo.pulp_labels.get(OSV_RH_ECOSYSTEM_CPES_LABEL)
        ):
            # 'osv.dev cpe' must be provided for Red Hat ecosystem
            return len(cpes) > 0
        return False

    def verify_file(self):
        uploaded_file = self.validated_data["package_json"]
        temp_file = PulpTemporaryFile.init_and_validate(uploaded_file, None)
        try:
            lock_file_content_json = json.load(uploaded_file)
            validate(instance=lock_file_content_json, schema=NPM_PACKAGE_LOCK_SCHEMA)
            temp_file.save()
        except ValidationError as validation_err:
            raise serializers.ValidationError(
                _(f"Invalid package-lock.json: {validation_err.message}")
            ) from validation_err
        except json.JSONDecodeError as exc:
            raise serializers.ValidationError(_("Invalid JSON format.")) from exc

        return temp_file.pk


class NpmManifestBackfillSerializer(serializers.Serializer):
    """Request body for the npm manifest backfill endpoint."""

    repository = serializers.CharField(
        help_text="Npm repository href or UUID.",
    )
    overwrite = serializers.BooleanField(
        default=False,
        required=False,
        help_text="Replace existing manifests instead of only filling empty ones.",
    )
