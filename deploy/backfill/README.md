# Snowpipe backfill Jobs (PULP-2835)

One-shot replay of the hourly access/content log exports into the Snowpipe bucket.
Each Job runs the stock `export-*` CLI for every hour in `[START, END)`, archives the
Parquet file in the backup bucket, uploads it to `s3://<dataverse bucket>/data/`
(maven: `data/maven/`) as `..._<HOUR>_<SUFFIX>.parquet`, and only then writes a
`backfill/<type>/<suffix>/<HOUR>.done` marker. Archiving first means a failure can never
leave a file that Snowpipe ingested with nothing recorded. Reruns skip finished hours, so
a failed or killed Job is safe to rerun.

## How it is deployed

Nothing here is run by hand on the cluster. `deploy/clowdapp.yaml` carries:

* a ConfigMap `pulp-backfill-exports` holding `backfill_exports.py` (a unit test keeps
  it identical to the file in this directory - edit the file, then copy it into the
  ConfigMap),
* four Clowder jobs `backfill-snowpipe-{access,python,rpm,maven}-<BACKFILL_RUN>`, and
* four `ClowdJobInvocation`s with the same names, so each Job starts when the
  template is applied.

The Jobs are driven by template parameters that **default to empty**. With
`BACKFILL_LOG_GROUP` empty every Job logs "Skipping" and exits 0 before installing
anything, so stage and the old CRC namespaces only run a no-op. The secret refs are
`optional: true` for the same reason (an ephemeral namespace may not carry them); the
script then fails fast on the variables it actually needs.

Only the `pulp-prod.pulpp01ue1` section of `app-interface/data/services/pulp/deploy.yml`
sets the parameters. Every run needs its own `BACKFILL_RUN` label, because a completed
`ClowdJobInvocation` never reruns. Keep `BACKFILL_SUFFIX` constant across runs: markers
are keyed type/suffix/hour, so a different suffix would load the same hours twice.

**Sequence** (each step is one app-interface MR, only after the previous one finished):

```yaml
# 1. promote the ref alone: the default -v1 invocations run as harmless no-ops
#    (BACKFILL_LOG_GROUP is still empty)

# 2. smoke: one day
BACKFILL_RUN: "smoke"
BACKFILL_LOG_GROUP: "pulpp01ue1.pulp-prod"
BACKFILL_START: "2026-11-20T00:00:00Z"
BACKFILL_END: "2026-11-21T00:00:00Z"
BACKFILL_END_ACCESS: "2026-11-21T00:00:00Z"

# 3. full range (only after all four smoke jobs are done and Snowflake was checked)
BACKFILL_RUN: "full"
BACKFILL_LOG_GROUP: "pulpp01ue1.pulp-prod"
BACKFILL_START: "2026-09-03T00:00:00Z"
BACKFILL_END: "2026-12-02T02:00:00Z"          # python, rpm, maven
BACKFILL_END_ACCESS: "2026-12-02T03:00:00Z"   # access: its 02:00 hour crashed

# 4. catch-up for a later outage, then remove every BACKFILL_* override
BACKFILL_RUN: "catchup"
BACKFILL_LOG_GROUP: "pulpp01ue1.pulp-prod"
BACKFILL_START: "2026-12-02T16:00:00Z"
BACKFILL_END: "2026-12-03T02:00:00Z"
BACKFILL_END_ACCESS: "2026-12-03T03:00:00Z"
```

`BACKFILL_END_ACCESS` is optional: the access job falls back to `BACKFILL_END` when it
is empty. Never change `BACKFILL_RUN` while a job from the previous run is still
running: both pods would race onto the same hours and the markers only protect windows
that already finished. Retrying the windows a run reported as failed means another MR
with a new `BACKFILL_RUN` (for example `full-retry1`) and the **same** `BACKFILL_SUFFIX`;
the finished hours are skipped through their markers. The four jobs share
`BACKFILL_RUN`, `BACKFILL_LOG_GROUP` and the rest of the parameters, so they always
launch together; `BACKFILL_WORKERS` is the only per-run knob shared by all four. After a
run completes, delete the `BACKFILL_*` entries from `deploy.yml` so nothing re-triggers
by accident.

Read-only progress checks (from the cluster or CloudWatch): the Jobs' pod logs print
`OK <type> <hour> rows=N` per window and a final `Done: ok=... failed=...` line; the
backup bucket holds `backfill/<type>/<suffix>/<HOUR>.done` markers.

## Bucket values

The `dataverse` secret stores the bucket **and** key prefix in one value
(`dataverse-prod-snowpipe/source-prod-pulp`); the production CronJobs rely on that when
they build `s3://<value>/data/<file>` and `upload-parquet` takes the first segment as the
bucket. The driver splits the value the same way (`parse_bucket_uri`), so the objects land
in bucket `dataverse-prod-snowpipe` under `source-prod-pulp/data/`. The backup bucket
(`pulp-dataverse-s3`) is a plain bucket name and is split defensively too.

## Rules that keep the data correct

* **`SUFFIX` must be unique per log group.** Snowpipe skips object paths it already
  loaded, so a replayed hour needs a different name than the CronJob's
  `pulp_content_rpm_<HOUR>.parquet`. Use `backfill` for `pulpp01ue1.pulp-prod` and
  `backfillcrc` for the old `crcp01ue1.pulp-prod` group. Both still match the pipe
  patterns (`pulp_content_rpm_.*.parquet`, ...).
* **Never replay hours Snowflake already holds from the same log group.** This is the
  one guard the code cannot enforce. The dedicated-cluster group
  (`pulpp01ue1.pulp-prod`) was never exported before 2026-12-02T02:00Z, so it is safe
  for the whole range. A replay of the old group must be split into **contiguous runs of
  zero-row hours** (one run per gap, same `BACKFILL_SUFFIX=backfillcrc`, new
  `BACKFILL_RUN`), because the driver takes a single range: any already-loaded hour
  inside it would be loaded twice.
* Stop the range at the first hour the CronJobs already covered (`2026-12-02T02:00:00Z`),
  except `access`, which hit the old 1Gi memory limit on peak hours - end it at
  `2026-12-02T03:00:00Z`.
* CloudWatch retention is 90 days, so the oldest hours disappear daily.

## After the files land

1. Wait for `system$pipe_status` to show `pendingFileCount = 0` and no errors on the four
   pipes: `PULP_API_ACCESS_LOGS_PIPE`, `PULP_PYTHON_DOWNLOAD_LOGS_PIPE`,
   `PULP_RPM_DOWNLOAD_LOGS_PIPE`, `PULP_MAVEN_DOWNLOAD_LOGS_PIPE`. `pendingFileCount = 0`
   alone does not prove the files loaded, so also check
   `TABLE(SNOWPIPE_DB.INFORMATION_SCHEMA.COPY_HISTORY(...))` (14-day window) for
   `status <> 'LOADED'` or `error_count > 0` on the `_backfill.parquet` files
   (`_backfillcrc.parquet` for a replay of the old log group).
2. `dbt run --full-refresh --select +path:models/marts` - the incremental staging
   filter `timestamp > max(event_timestamp)` drops every backfilled row otherwise.
   Coordinate with the hourly Astro DAG so the two do not overlap, and keep in mind that
   `--full-refresh` rebuilds from the raw tables: if any upstream table has shorter
   retention than the marts, that history is lost.
3. Compare daily Snowflake counts against CloudWatch for a few sample days.

## Capacity

Each worker runs one exporter process, which peaks around 0.9-1.3 GB for a busy access
hour and less for the rest, so 3 workers need ~4 GB: the jobs request 4Gi and are capped
at 6Gi. Four jobs therefore ask for 16Gi of requests in the namespace, so check the
`ResourceQuota` before launching them all at once. Lower `BACKFILL_WORKERS` if a job
reports OOM-killed windows.

Measured per busy hour from a laptop: maven ~40s, python ~70s, rpm ~90s, access ~105s
(12+ five-minute CloudWatch queries each). The 2026-09-03T00:00Z -> 2026-12-02T02:00Z
range is 2,162 hours: roughly 8 hours for maven and about 21 for access at 3 workers,
less in-cluster. Four jobs at 3 workers stays under the 30 concurrent Logs Insights
queries limit shared with the hourly CronJobs, so raise `BACKFILL_WORKERS` only together
with the memory limit.
