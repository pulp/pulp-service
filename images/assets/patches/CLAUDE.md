# Patches

Patches applied to upstream packages during the container image build.
Each patch modifies files installed into site-packages via the Dockerfile.

## Validation notes

Apply the existing stack with GNU `patch`, as the Dockerfiles do. Some older
patches rely on its context matching and do not apply with `git apply`.
When testing an isolated source tree through `oci-env exec`, set `PYTHONPATH`
after `sudo -u pulp`; sudo can remove it even with `-E`.

## Upstream Repositories

| Patch prefix     | GitHub repository                                          | PyPI package     | Current version tag |
| ---------------- | ---------------------------------------------------------- | ---------------- | ------------------- |
| `pulpcore/`      | [pulp/pulpcore](https://github.com/pulp/pulpcore)          | pulpcore         | 3.126.0             |
| `pulp_file/`     | [pulp/pulpcore](https://github.com/pulp/pulpcore)          | (bundled)        | 3.112.0             |
| `pulp_container/`| [pulp/pulp_container](https://github.com/pulp/pulp_container) | pulp-container | 2.28.0              |
| `pulp_python/`   | [pulp/pulp_python](https://github.com/pulp/pulp_python)    | pulp-python      | 3.38.0              |
| `pulp_maven/`    | [pulp/pulp_maven](https://github.com/pulp/pulp_maven)      | pulp-maven       | 0.39.0              |
| `pulp_rpm/`      | [pulp/pulp_rpm](https://github.com/pulp/pulp_rpm)          | pulp-rpm         | 3.39.2              |
| `storages/`      | [jschneier/django-storages](https://github.com/jschneier/django-storages) | django-storages | 1.14.6 |

Versions are pinned in `pulp_service/requirements.txt`. Django-storages is a
transitive dependency pinned in pulpcore's `pyproject.toml`.

## Decommissioned: OCI Storage

The custom OCI storage backend (`OCIStorage`, ORAS client, Quay.io blob storage) has been
**decommissioned**. The following patches and dependencies were removed:

- Patch 0010 — oras blob URL redirect support
- Patch 0011 — OCIStorage backend registration in pulpcore
- Patch 0028 — OCI manifest creation on publication
- `oras` Python dependency and `pulp_service/app/storage.py`

The separate `oci-storage-backup-setup` repository is unaffected.

## Patches

### 0090 - Memoize the simple page repository version resolution

- **Package:** pulp_python
- **Files:** `pulp_python/app/pypi/views.py`
- **Description:** The Simple API `list` view's decorator chain is `cache_control(condition(PythonApiCache(list)))`. Django's `condition` decorator calls the last-modified and etag callbacks unconditionally on every request, and both `_last_modified_func` and `_etag_func` each called `_get_repo_version`, which resolves the distribution (select_related over repository/publication/remote) and the repository version against the database: two full resolutions per request, on every 200 and every 304 (on pulpp01ue1, 83.5% of origin requests are 304s paying this cost; see PULP-3208). Fix: `_get_repo_version` memoizes the resolution as an attribute on the request object. Both callbacks receive the same DRF `Request` instance (the one `APIView.dispatch` created via `initialize_request`; Django 5.2's `condition` passes that same object to both callbacks and to the wrapped view), and a plain instance attribute is found before DRF's `__getattr__` delegation to the underlying `HttpRequest`, so the memo is set and read on the same object in both calls. An unresolvable path memoizes `None`, so the 404 path stays one lookup too. No behavior change: same ETag, same Last-Modified, same responses.
- **Tests:** `pulp_service/pulp_service/tests/unit/test_pypi_simple_condition_queries.py` runs the full in-process stack against the real test database and counts the `core_distribution`/`base_path` queries on a 304: exactly 2 with the patch, 3 without, so it fails on unpatched pulp_python. Two code paths resolve the distribution by base_path on a conditional request: `PulpServiceAccessPolicy._check_pypi_safe_method_access` reads `view.distribution` during DRF's `initial()`, one query independent of the patch, and the condition callbacks themselves, two queries unpatched and one with the shared request memo. Runs in the `test-pulp-service-unit` CI suite.
- **Upstream:** pulp_python PR to be opened only after the fix is proven in prod (304 p50 compared for a day before and a day after), per the patch-first rule. Drop this patch once a pulp_python release containing the change is pinned.

### 0089 - Avoid a SAVEPOINT per batch when seeding an unversioned repository

- **Package:** pulpcore
- **Files:** `pulpcore/app/models/repository.py`
- **Description:** `RepositoryMembership.add_content()` (the unversioned-repository seeding path) adds content in `BATCH_SIZE`-row (2000) batches and wrapped **each batch** in its own `with transaction.atomic()`. On its own that is one real transaction per batch and harmless, but `pulp_maven`'s `convert_to_unversioned` task seeds the whole base version through this method inside a single outer `transaction.atomic()` (needed so a seed failure rolls the flip back). Nested in that outer transaction, every batch becomes a **SAVEPOINT / writing subtransaction**. Converting a large repository (~5.4M artifacts observed in prod) opens ~2,700 subtransactions in one top-level transaction, overflowing each backend's 64-entry subxid cache; once overflowed, **every** backend in the cluster must consult `pg_subtrans` for tuple visibility, serializing the database on `LWLock:SubtransSLRU` for the ~55-minute duration of the conversion and stalling worker heartbeats (risking workers being marked missing and losing tasks). Fix: change the per-batch `transaction.atomic()` to `transaction.atomic(savepoint=False)`. At the top level this is unchanged (one real transaction per batch); nested in an outer transaction the batches run directly in it and open **no** subtransactions, so the subxid cache never overflows. A failed batch still aborts the enclosing transaction, so the all-or-nothing guarantee is preserved. Reported as [pulp/pulp_maven#615](https://github.com/pulp/pulp_maven/issues/615).
- **Upstream:** root cause is in pulpcore, not pulp_maven. Fix + a discriminating unit test (`test_add_content_opens_no_savepoint_per_batch`, which asserts seeding inside an outer atomic emits zero `SAVEPOINT` statements) are on the local pulpcore branch `maven-615/fix-subtransaction-churn` (off `pulp/pulpcore` main); the region is identical in 3.126.0, so this patch applies on the pinned release. Pulpcore PR not yet opened. Drop this patch once a pulpcore release containing the change is pinned.

### 0088 - profile_artifacts S3 redirect for non-redirect domains

- **Package:** pulpcore
- **Files:** `pulpcore/app/viewsets/task.py`
- **Description:** The `profile_artifacts` task action builds each URL with `get_artifact_url(pa.artifact)`. For a domain with `redirect_to_object_storage=False`, `get_artifact_url` serves via the content app and calls `ArtifactDistribution.objects.get()` (domain-scoped). pulpcore only auto-creates that distribution (post_migrate `_populate_artifact_serving_distribution`) when the **global** `REDIRECT_TO_OBJECT_STORAGE` setting is False, and only in the default domain — so a **per-domain** `redirect_to_object_storage=False` override (e.g. `lightwell`, `tmp-centralized-auth`) has no ArtifactDistribution, and every profiled task's `profile_artifacts` returns HTTP 500 (`ArtifactDistribution.DoesNotExist`). Observed in prod: the PULP-2863 config on lightwell's `java-validated-landing` profiled ~21 tasks, all 500 on retrieval. Fix: in `profile_artifacts`, when the artifact's domain uses S3 storage (`S3Boto3Storage`/`S3Storage`), return a presigned S3 URL directly (`artifact_file.storage.url(...)`, the same call as `get_artifact_url`'s S3 branch) regardless of `redirect_to_object_storage`; fall back to `get_artifact_url` for other backends. `profile_artifacts` is admin-only (`core.view_task_profile_artifacts`), so a short-lived presigned URL for a diagnostic does not undermine the domain's end-user content-serving policy. Behavior is unchanged for redirect=True domains (they already presign) and FileSystem domains (still via `get_artifact_url`).
- **Upstream:** [pulp/pulpcore#8420](https://github.com/pulp/pulpcore/issues/8420) — `get_artifact_url()` 500s for a domain with `redirect_to_object_storage=False` and no `ArtifactDistribution` (the auto-creation handler keys off the global setting only, so per-domain overrides are uncovered). This patch fixes only the `profile_artifacts` caller; drop it once a pulpcore release with a general fix is pinned.

### 0087 - Enable task profiling from profiling configs

- **Package:** pulpcore
- **Files:** `pulpcore/tasking/_util.py`
- **Description:** Makes the task-execution path honor pulp-service `TaskProfilingConfig` records (PULP-2863, the behavior PULP-2862 deliberately left out). In `_perform_task`, when a task has no `profile_options` set via the `X-Task-Diagnostics` header, it consults configs matching the task's `task_name` and one of its reserved repositories (matched by PRN against `reserved_resources_record`), samples each config's `probability`, and runs the union of the selected configs' profilers. The result is intersected with `settings.TASK_DIAGNOSTICS` by the existing code, so a profiler not enabled on the worker is skipped — identical to the header path, producing the same retrievable `profile_artifacts`. The `pulp_service` import is lazy and guarded, so a pulpcore without pulp_service (or a task with no matching/selected config) behaves exactly as before, with no added overhead.
- **Upstream:** not submitted and not upstreamable as-is: the carry reads a pulp_service model, and pulpcore must not depend on pulp_service. Intentional service-only patch (a general pulpcore extension point would be the upstream path, out of scope for PULP-2863). Functional tests live in `pulp_service/pulp_service/tests/functional/test_task_profiling.py`.

### No patch: HeaderContentGuard jq handling

HeaderContentGuard's jq behaviour is **not** a patch. pulpcore 3.124.0 (CVE-2026-123084)
restricts `jq_filter` to dotted paths, and the filters already deployed cannot all be rewritten.
`pulp_service.app.header_content_guard_overrides` replaces `HeaderContentGuard.permit` and
`HeaderContentGuardSerializer.validate_jq_filter` from `PulpServicePluginAppConfig.ready()`, using
`pulp_service.app.jq_filter_policy` to validate a small grammar before running the filter in jq
with the environment shadowed. Keeping this out of the patch stack means no build-time hunk can
drift from the pulpcore version, and the tokenizer, parser and tests are ordinary source.

### 0085 - Batch RepositoryContent inserts in add_content

- **Package:** pulpcore
- **Files:** `pulpcore/app/models/repository.py`
- **Description:** `RepositoryVersion.add_content()` materialized one `RepositoryContent` instance per content unit into a single Python list and then called `RepositoryContent.objects.bulk_create()` with no `batch_size`. For a large `base_version` (millions of units, e.g. a ~2M-unit copy) the per-instance list alone consumes several GB of RAM, scaling linearly with repository size, and can trigger an OOM kill of a memory-constrained worker (8 GiB observed). Fix: introduce a module-level `REPOSITORY_CONTENT_BATCH_SIZE = 2000` and construct + insert the `RepositoryContent` rows in fixed-size batches, so peak memory is O(batch) instead of O(len(to_add)). The to-add pks are sorted before batching so concurrent inserts acquire row locks in a consistent order. Delivers the fix for https://github.com/pulp/pulpcore/issues/8374.
- **Upstream:** not yet submitted (GitHub issue [pulp/pulpcore#8374](https://github.com/pulp/pulpcore/issues/8374) open; PR deferred). The fix + a discriminating unit test are committed on the local pulpcore branch `8374-batch-repository-content`. Drop this patch once a pulpcore release containing the change is pinned.

### 0084 - Fix comps.xml upload 500 for non-superusers

- **Package:** pulp_rpm
- **Files:** `pulp_rpm/app/viewsets/comps.py`
- **Description:** `CompsXmlViewSet` is a plain `ViewSet` with no `serializer_class`, but its access policy uses the `has_required_repo_perms_on_upload` condition, which instantiates `view.serializer_class` to validate the request for every non-superuser. That raised `AttributeError` during the permission check, so `POST /rpm/comps/` returned a 500 for any regular user (seen in prod on 2026-11-27 for the `public-copr-stage` domain). Fix: set `serializer_class = CompsXmlSerializer` on the viewset. The condition then validates the payload and checks `rpm.modify_content_rpmrepository` / `rpm.view_rpmrepository` on the target repository, as intended. Note that a non-superuser upload without `repository` now gets a 400 (`Destination upload repository was not provided.`) instead of a 500.
- **Upstream:** Candidate for a pulp_rpm fix. Drop this patch once a pulp-rpm release with the fix is pinned.

### 0083 - Per-domain DB application_name for Performance Insights

- **Package:** pulpcore
- **Files:** `pulpcore/app/util.py`, `pulpcore/middleware.py`, `pulpcore/content/authentication.py`, `pulpcore/app/contexts.py`
- **Description:** Tags each DB connection's `application_name` with `pulp-<proc>:<domain>` (proc ∈ {api, content, worker}) at the four points where the domain becomes known — API middleware (`DomainMiddleware.process_view`), content auth (`validate_domain`), and the sync/async worker task contexts — so RDS Performance Insights can break down `db.load` per tenant via its Top Applications dimension, without touching individual query call sites. The `set_db_application_name` helper truncates the value to the 63-byte Postgres cap (UTF-8 safe) and suppresses DB errors so it never breaks a request, task, management command, or migration. No setting/toggle — the patch's presence is the switch. Delivers PULP-2747.
- **Upstream:** not yet submitted (tracked for a follow-up pulpcore PR). Drop this patch once a pulpcore release with the change is pinned.

### 0082 - Retry Redis commands on READONLY after a failover

- **Package:** pulpcore
- **Files:** `pulpcore/app/redis_connection.py`
- **Description:** An ElastiCache service update (applied by app-interface ERv2) patches the replica, fails over, then patches the old primary. After the failover the old primary stays up as a replica, and the pooled redis-py sockets still connected to it got `READONLY` (`You can't write against a read only replica`) on every lock acquire/release Lua script until ElastiCache restarted the node. On stage (2026-11-13) that meant ~4 minutes of worker errors (~28K GlitchTip events). Fix: add `retry_on_error=[ReadOnlyError]` to the shared connection kwargs, so redis-py drops the stale socket and reconnects (re-resolving the primary endpoint) before retrying, using the existing 3-retry budget. Retrying the Lua scripts is safe: a replica rejects the first write, so nothing has changed when the error is returned. Also fixes a pre-existing bug: under redis-py 8 and later, pulpcore passed the sync `redis.retry.Retry` to the asyncio client as well. Its `call_with_retry` never awaits the command, so the content app's async client silently had no retries at all. Each client class now gets its matching `Retry`.
- **Upstream:** Candidate for a pulpcore fix (ideally a configurable `REDIS_CONNECTION_OPTIONS` setting).

### 0081 - Fix task cancellation during graceful worker shutdown

- **Package:** pulpcore
- **Files:** `pulpcore/tasking/worker.py`, `pulpcore/tasking/redis_worker.py`
- **Description:** A graceful worker shutdown (SIGTERM, e.g. during a rollout) sets `task_grace_timeout = None` so the worker waits forever for the in-flight task. The cancel path reused that same field as its kill deadline, so canceling the task only logged `Wait for canceled task to abort.` forever and never sent SIGUSR1. The task stayed `canceling`, and the worker couldn't exit but kept heartbeating, so it held the task's exclusive resource locks indefinitely and blocked every task queued on them (seen in prod: a straggler pod wedged on a canceled `upload_group` task with 122 tasks queued behind its repository lock). Fix: a separate per-task `cancel_kill_deadline` so a cancel aborts the task whatever the shutdown grace setting. Also, once a task is being aborted, the shutdown branch no longer overrides its state, so it stays `canceled` instead of becoming `failed`.
- **Upstream:** pulp/pulpcore#8304. Drop this patch once a pulpcore release with that fix is pinned.

### 0078 - Return an authentication challenge for missing identity headers

- **Package:** pulpcore
- **Files:** `pulpcore/app/models/publication.py`, `pulpcore/content/handler.py`
- **Description:** Makes both `HeaderContentGuard` and `FeatureContentGuard` raise `AuthenticationError` (instead of `PermissionError`) when the `x-rh-identity` header is missing, preserves that result through composite content guards, and maps it to `401 Unauthorized` with a `WWW-Authenticate: Basic` challenge (realm derived from `CONTENT_ORIGIN`) in the content app. Ordinary authorization denials remain `403 Forbidden`. The patch also keeps guard-presence caching safe for both responses and unexpected guard exceptions.

### 0022 — Adds authentication to the mvn deploy api

- **Package:** pulp_maven
- **Files:** `pulp_maven/app/maven_deploy_api.py`, `pulp_maven/app/urls.py`
- **Description:** Removes the disabled authentication classes from the Maven deploy API view and re-roots the Maven API URL from `/pulp/maven/` to `/api/pulp/maven/`.

### 0031 — Replace ResponseContentDisposition in CloudFront

- **Package:** django-storages
- **Files:** `storages/backends/s3.py`
- **Description:** Fixes CloudFront signed URL generation by replacing the uppercase `ResponseContentDisposition` query parameter with the lowercase `response-content-disposition` form that CloudFront expects.

### 0032 — Disable the timestamp of interest query

- **Package:** pulpcore
- **Files:** `pulpcore/app/models/content.py`
- **Description:** Removes the `SELECT FOR UPDATE` timestamp-of-interest refresh query that caused deadlocks under high concurrency, replacing it with a no-op stub.

### 0044 — Move content app heartbeat to a thread

- **Package:** pulpcore
- **Files:** `pulpcore/content/__init__.py`
- **Description:** Converts the content app heartbeat from an async coroutine to a synchronous thread with a shutdown event. Replaces `asyncio.sleep` with `threading.Event.wait` and async ORM calls with synchronous ones.

### 0049 — Skip content units validation

- **Package:** pulpcore
- **Files:** `pulpcore/app/serializers/repository.py`
- **Description:** Skips the content unit existence check and timestamp-of-interest update when adding more than 10,000 content units to a repository version, avoiding client request timeouts on large batch operations.

### 0058 — Fix migrate backend task

- **Package:** pulpcore
- **Files:** `pulpcore/app/tasks/migrate.py`
- **Description:** Fixes the storage backend migration task to handle artifacts that fail to migrate gracefully, collecting skipped items instead of raising a `ValidationError` on first failure.

### 0063 — Redirect large artifacts to object storage

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** Adds a `LARGE_FILE_REDIRECT_THRESHOLD` (1.7 GB) so that artifacts exceeding the threshold are always redirected to object storage, even when `domain.redirect_to_object_storage` is False. Prevents large file downloads from being served directly through the content app.

### 0065 — Route content pull-through writes to primary

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** Routes pull-through caching operations and failed-download updates to the primary database while content reads use the replica.

### 0066 — Use Cache-Control max-age for Redis TTL (non-redirect domains only)

- **Package:** pulpcore
- **Files:** `pulpcore/cache/cache.py`, `pulpcore/content/handler.py`
- **Description:** Sets `Cache-Control: max-age=86400` on content app responses and uses that value as the Redis cache entry TTL, but only when the domain has `redirect_to_object_storage=False` (content streamed through the app). When `redirect_to_object_storage=True`, responses are redirects to signed S3/CloudFront URLs with limited lifetimes, so the Redis TTL is left at the default to avoid serving expired signed URLs from cache.

### 0067 — Make cached ArtifactResponse DB-free

- **Package:** pulpcore
- **Files:** `pulpcore/cache/cache.py`
- **Description:** Replaces the old 0067 skip-caching workaround with a proper fix. Instead of storing `artifact_pk` in the Redis cache entry (which required a DB round-trip on every cache HIT via `Artifact.objects.aget(pk=...)`, and couldn't work at all for path-index's unsaved in-memory artifacts), stores `storage_path` and `size` under a new `CachedArtifactResponse` type. On cache HIT, `CachedArtifactResponse` reconstructs a synthetic `Artifact` with a `CachedFile` (same pattern as pulp_maven's `IndexedFile`) — no DB query needed. This makes path-index responses fully cacheable in Redis (~25ms → ~5ms) and eliminates the DB round-trip on ALL `ArtifactResponse` cache hits (benefits non-path-index too). `ArtifactResponse` is kept in `RESPONSE_TYPES` so new workers can still read old-format cache entries (with `artifact_pk`) during rolling deployments; old workers encountering the new `CachedArtifactResponse` type treat it as a cache miss (no error). See PULP-2513.
- **Upstream:** Candidate for a pulpcore fix (cache entries should not require DB lookups).

### 0068 — Reset all DB connections on stale connection retry

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** `Handler._reset_db_connection()` only reset the `default` database alias, so when the content app's `ContentReplicaRouter` sent a read to the `replica` alias and that connection went stale (`OperationalError: the connection is closed`), the authentication retry in `pulpcore/content/authentication.py` kept hitting the same dead connection and failing. Resets every configured alias via `django.db.connections.all()` instead of just `default`.

### 0069 — Retry distribution match on replica conflict

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** `Handler._match_distribution()` had no retry logic around its `Distribution` lookup, so a Postgres hot-standby recovery conflict on the read replica (`OperationalError: terminating connection due to conflict with recovery`) surfaced as an unhandled 500 on every content-app request. Catches `InterfaceError`/`DatabaseError` around the query, resets connections via `_reset_db_connection()` (patch 0068), and retries once.

### 0070 — Retry publication lookup on replica conflict

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** `_match_and_stream()` calls `distro.get_repository_publication_and_version()` (in `pulpcore/app/models/publication.py`), which runs `self.publication.cast()` — an unguarded multi-table query. This call site was missed by patch 0069, so it still surfaced raw `OperationalError: terminating connection due to conflict with recovery` 500s from the content app when the read replica killed the query mid-flight (seen in production for `rpm_rpmpublication` lookups). Adds `Handler._get_repository_publication_and_version()`, wrapping the call with the same catch-reset-retry pattern as patch 0069.

### 0071 — Retry content guard lookup on replica conflict

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** `Handler._permit()` accesses `distribution.content_guard`, a lazily-loaded FK not covered by `_match_distribution()`'s `select_related()`, so it issues its own unguarded query. Seen in production as `OperationalError: the connection is closed` from the content app (a stale replica connection, distinct from the recovery-conflict variant fixed by patches 0069/0070) when resolving a `MavenDistribution`'s content guard. Wraps the `distribution.content_guard` access with the same catch-reset-retry pattern, calling `Handler._reset_db_connection()` (patch 0068) before retrying once.

### 0073 — Never decrease Redis hash TTL when caching a new entry

- **Package:** pulpcore
- **Files:** `pulpcore/cache/cache.py`
- **Description:** Pulp's content cache stores all entries for one distribution in a single Redis hash. Every `set()` call ran `EXPIRE` on the hash key, resetting the TTL for **all** entries. When a cacheable 404 (no `Cache-Control` header) was stored with the default `EXPIRES_TTL` of 600 s, it reset the hash TTL from 86400 s (set by artifact entries via patch 0066) back to 600 s. After 10 minutes Redis evicted the entire hash — including artifact entries that should have lived for 24 hours. This caused perpetual `X-PULP-CACHE: MISS` on every request because the cache never survived long enough to serve a HIT. Fix: check the current TTL before calling `EXPIRE` and only increase it, never decrease. Additionally, caps the in-entry `expires` for `HTTPFound` (redirect) entries at `DEFAULT_EXPIRES_TTL` (600 s) as defense-in-depth. Patch 0066 already skips the max-age TTL override for domains with `redirect_to_object_storage=True`, but patch 0063 forces large files (>1.7 GB) through redirect even on non-redirect domains — without this cap, those redirect entries would cache expired pre-signed S3/CloudFront URLs for up to 23 hours.
- **Upstream:** Candidate for a pulpcore fix (defense against mixed-TTL hash entries).

### 0074 — No-store Cache-Control on 302 redirects

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** When a content-artifact response is a 302 redirect (`HTTPFound`) — e.g. large artifacts routed to object storage per patch 0063, or redirect-to-object-storage domains — the redirect carried no cache directives, so the short-lived pre-signed S3/CloudFront URL in the `Location` header could be cached by intermediaries and replayed after it expired. Fix: set `Cache-Control: private, no-store` on the `HTTPFound` response before raising it, so redirect responses (and their transient signed URLs) are never cached. Complements patch 0073, which caps the in-cache TTL for redirect entries; this patch stops the redirect itself from being cached downstream.
- **Upstream:** Candidate for a pulpcore fix (redirect responses should not be cacheable).

### 0075 — Retry content artifact lookups on replica conflict

- **Package:** pulpcore
- **Files:** `pulpcore/content/handler.py`
- **Description:** `_match_and_stream()` runs three more unguarded `ContentArtifact` queries that patches 0069-0071 didn't cover: the pass-through publication lookup, and (for repository versions served without a publication) the `index.html` existence check and the final content-artifact lookup. Seen in production as `OperationalError: canceling statement due to conflict with recovery` from the content app (a `core_contentartifact` lookup by `relative_path` scoped to a repository version's content, e.g. for a Maven repo) when the read replica killed the query mid-flight during hot-standby recovery. Adds `Handler._retry_content_artifact_query()`, a reusable async wrapper around the same catch-reset-retry pattern as patches 0069/0070, and applies it at all three call sites. Rebased onto pulpcore 3.126.0: the `index.html` existence probe and the final content-artifact lookup now branch on `isinstance(repo_version, RepositoryMembership)` (the new unversioned path index). The retry wrapper is applied to **both** branches — the versioned `ContentArtifact` queries that prod uses today, and the tech-preview `RepositoryContentArtifact` path-index reads (`.aexists()` probe and `.aget()` lookup) — so a replica-recovery conflict is retried whichever serving path is taken. Each probe is wrapped in a local coroutine/lambda so every retry rebuilds the queryset.
