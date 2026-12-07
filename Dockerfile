FROM registry.access.redhat.com/ubi9/ubi
ARG PYTHON_VERSION=3.12
ENV PYTHONUNBUFFERED=0
ENV DJANGO_SETTINGS_MODULE=pulpcore.app.settings
ENV PULP_SETTINGS=/etc/pulp/settings.py
ENV _BUILDAH_STARTED_IN_USERNS=""
ENV BUILDAH_ISOLATION=chroot
ENV PULP_GUNICORN_TIMEOUT=${PULP_GUNICORN_TIMEOUT:-90}
ENV PULP_API_WORKERS=${PULP_API_WORKERS:-2}
ENV PULP_CONTENT_WORKERS=${PULP_CONTENT_WORKERS:-2}

ENV PULP_GUNICORN_RELOAD=${PULP_GUNICORN_RELOAD:-false}
ENV PULP_WORKERS=2
ENV PULP_HTTPS=false
ENV PULP_STATIC_ROOT=/var/lib/operator/static/


# Install updates & dnf plugins before disabling python36 to prevent errors
# COPY images/repos.d/*.repo /etc/yum.repos.d/
COPY images/repos.d/centos9-crb.repo /etc/yum.repos.d/
COPY images/repos.d/centos9-appstream.repo /etc/yum.repos.d/
RUN dnf -y install dnf-plugins-core && \
    dnf -y install https://dl.fedoraproject.org/pub/epel/epel-release-latest-9.noarch.rpm && \
    # dnf config-manager --set-enabled powertools && \
    dnf -y update

# lsof & procps-ng(`ps`) are needed for running pytests (unit/functional)
#
# glibc-langpack-en is needed to provide the en_US.UTF-8 locale, which Pulp
# seems to need.
#
# The last 5 lines (before clean) are needed until python3-createrepo_c gets an
# RPM upgrade to 0.16.2. Until then, we install & build it from PyPI.
#
# TODO: Investigate differences between `dnf builddep createrepo_c` vs the list
# of dependencies below. For example, drpm-devel.
RUN dnf -y install python${PYTHON_VERSION} python${PYTHON_VERSION}-cryptography python${PYTHON_VERSION}-devel python${PYTHON_VERSION}-pip && \
    dnf -y install openssl openssl-devel && \
    dnf -y install wget git && \
    dnf -y install lsof procps-ng && \
    dnf -y install python${PYTHON_VERSION}-psycopg2 && \
    dnf -y install redhat-rpm-config gcc && \
    dnf -y install glibc-langpack-en && \
    dnf -y install python${PYTHON_VERSION}-setuptools && \
    dnf -y install swig && \
    dnf -y install ostree-libs ostree --allowerasing --nobest && \
    dnf -y install patch && \
    dnf -y install jq && \
    dnf -y install zstd

RUN dnf clean all

RUN python${PYTHON_VERSION} -m venv --system-site-packages /usr/local/lib/pulp

ENV PATH="/usr/local/lib/pulp/bin:${PATH}"

# Needed to prevent the wrong version of cryptography from being installed,
# which would break PyOpenSSL.
# Need to install optional dep, rhsm, for pulp-certguard
RUN pip install --upgrade pip setuptools wheel && \
    rm -rf /root/.cache/pip && \
    pip install  \
         rhsm \
         setproctitle \
         "gunicorn>=22.0,<25.1.0" \
         python-nginx \
         django-storages\[boto3,azure]\>=1.12.2 \
         requests\[use_chardet_on_py3] \
         importlib-metadata \
         watchtower && \
         rm -rf /root/.cache/pip


COPY pulp_service/ /tmp/pulp_service

RUN pip install /tmp/pulp_service && \
  rm -rf /root/.cache/pip

RUN groupadd -g 700 --system pulp
RUN useradd -d /var/lib/pulp --system -u 700 -g pulp pulp

RUN mkdir -p /etc/pulp/certs \
             /etc/ssl/pulp \
             /var/lib/operator/static \
             /var/lib/pgsql \
             /var/lib/pulp/assets \
             /var/lib/pulp/media \
             /var/lib/pulp/scripts \
             /var/lib/pulp/tmp

RUN chown pulp:pulp -R /var/lib/pulp \
                       /var/lib/operator/static

COPY images/assets/route_paths.py /usr/bin/route_paths.py
COPY images/assets/wait_on_postgres.py /usr/bin/wait_on_postgres.py
COPY images/assets/wait_on_database_migrations.sh /usr/bin/wait_on_database_migrations.sh
COPY images/assets/set_init_password.sh /usr/bin/set_init_password.sh
COPY images/assets/add_signing_service.sh /usr/bin/add_signing_service.sh
COPY images/assets/pulp-api /usr/bin/pulp-api
COPY images/assets/pulp-content /usr/bin/pulp-content
COPY images/assets/pulp-resource-manager /usr/bin/pulp-resource-manager
COPY images/assets/pulp-worker /usr/bin/pulp-worker
COPY images/assets/log_middleware.py /usr/bin/log_middleware.py

USER pulp:pulp
RUN PULP_STATIC_ROOT=/var/lib/operator/static/ PULP_CONTENT_ORIGIN=localhost \
       pulpcore-manager collectstatic --clear --noinput --link
USER root:root

# This path seems to be hardcoded in tests
RUN ln -s /usr/local/lib/pulp/bin/pulpcore-manager /usr/local/bin/pulpcore-manager

RUN chmod 2775 /var/lib/pulp/{scripts,media,tmp,assets}
RUN chown :root /var/lib/pulp/{scripts,media,tmp,assets}

COPY images/assets/patches/0022-Adds-authentication-to-the-mvn-deploy-api.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0022-Adds-authentication-to-the-mvn-deploy-api.patch

COPY images/assets/patches/0031-Replace-ResponseContentDisposition-in-cloudfront.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0031-Replace-ResponseContentDisposition-in-cloudfront.patch

COPY images/assets/patches/0032-Disable-the-timestamp-of-interest-query.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0032-Disable-the-timestamp-of-interest-query.patch

COPY images/assets/patches/0034-Fix-profile-artifact-being-stored-in-default-domain.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0034-Fix-profile-artifact-being-stored-in-default-domain.patch



COPY images/assets/patches/0044-Move-content-app-heartbeat-to-a-thread.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0044-Move-content-app-heartbeat-to-a-thread.patch



COPY images/assets/keys/SIGSTORE-redhat-release3.pem /etc/pki/sigstore/SIGSTORE-redhat-release3
COPY images/assets/keys/SIGSTORE-konflux-stage.pem /etc/pki/sigstore/SIGSTORE-konflux-stage

COPY images/assets/patches/0049-Skip-content-units-validation.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0049-Skip-content-units-validation.patch

COPY images/assets/patches/0058-fix-migrate.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0058-fix-migrate.patch

COPY images/assets/patches/0063-Redirect-large-artifacts-to-object-storage.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0063-Redirect-large-artifacts-to-object-storage.patch

COPY images/assets/patches/0065-Route-content-pull-through-writes-to-primary.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0065-Route-content-pull-through-writes-to-primary.patch

COPY images/assets/patches/0066-use-cache-control-max-age-for-redis-ttl.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0066-use-cache-control-max-age-for-redis-ttl.patch

COPY images/assets/patches/0067-Make-cached-ArtifactResponse-DB-free.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0067-Make-cached-ArtifactResponse-DB-free.patch

COPY images/assets/patches/0068-Reset-all-db-connections-on-stale-connection-retry.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0068-Reset-all-db-connections-on-stale-connection-retry.patch

COPY images/assets/patches/0069-Retry-distribution-match-on-replica-conflict.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0069-Retry-distribution-match-on-replica-conflict.patch

COPY images/assets/patches/0070-Retry-publication-lookup-on-replica-conflict.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0070-Retry-publication-lookup-on-replica-conflict.patch

COPY images/assets/patches/0071-Retry-content-guard-lookup-on-replica-conflict.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0071-Retry-content-guard-lookup-on-replica-conflict.patch

COPY images/assets/patches/0073-never-decrease-redis-hash-ttl.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0073-never-decrease-redis-hash-ttl.patch

COPY images/assets/patches/0074-no-store-cache-control-on-302-redirects.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0074-no-store-cache-control-on-302-redirects.patch

COPY images/assets/patches/0075-Retry-content-artifact-lookups-on-replica-conflict.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0075-Retry-content-artifact-lookups-on-replica-conflict.patch

COPY images/assets/patches/0077-Experiment-directory-membership-dates.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0077-Experiment-directory-membership-dates.patch

COPY images/assets/patches/0078-Return-authentication-challenge-for-missing-identity.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0078-Return-authentication-challenge-for-missing-identity.patch

COPY images/assets/patches/0079-Log-Maven-path-index-fallback-reasons.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0079-Log-Maven-path-index-fallback-reasons.patch

COPY images/assets/patches/0081-Fix-task-cancellation-during-graceful-shutdown.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0081-Fix-task-cancellation-during-graceful-shutdown.patch

COPY images/assets/patches/0082-Retry-redis-on-readonly-replica.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0082-Retry-redis-on-readonly-replica.patch

COPY images/assets/patches/0083-per-domain-db-application-name.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0083-per-domain-db-application-name.patch

COPY images/assets/patches/0084-Fix-comps-upload-500-for-non-superusers.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0084-Fix-comps-upload-500-for-non-superusers.patch

COPY images/assets/patches/0085-Batch-RepositoryContent-inserts-in-add_content.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0085-Batch-RepositoryContent-inserts-in-add_content.patch

COPY images/assets/patches/0086-Allow-presence-only-jq-filter-in-HeaderContentGuard.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0086-Allow-presence-only-jq-filter-in-HeaderContentGuard.patch

COPY images/assets/patches/0087-Enable-task-profiling-from-profiling-configs.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0087-Enable-task-profiling-from-profiling-configs.patch

COPY images/assets/patches/0088-profile-artifacts-s3-redirect-for-nonredirect-domains.patch /tmp/
RUN patch -p1 -d /usr/local/lib/pulp/lib/python${PYTHON_VERSION}/site-packages < /tmp/0088-profile-artifacts-s3-redirect-for-nonredirect-domains.patch

RUN mkdir /licenses
COPY LICENSE /licenses/LICENSE

EXPOSE 80
