# Snowpipe backfill Jobs (PULP-2835)

One-shot replay of the hourly access/content log exports into the Snowpipe bucket.
Each Job runs the stock `export-*` CLI for every hour in `[START, END)`, uploads the
Parquet file to `s3://<dataverse bucket>/data/` (maven: `data/maven/`) as
`..._<HOUR>_<SUFFIX>.parquet`, copies it to the backup bucket and writes a
`backfill/<type>/<suffix>/<HOUR>.done` marker there. Reruns skip finished hours, so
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
anything, so stage and the old CRC namespaces only run a no-op. Only the
`pulp-prod.pulpp01ue1` section of `app-interface/data/services/pulp/deploy.yml` sets
the parameters:

```yaml
BACKFILL_LOG_GROUP: "pulpp01ue1.pulp-prod"
BACKFILL_START: "2026-09-03T00:00:00Z"
BACKFILL_END: "2026-12-02T02:00:00Z"          # python, rpm, maven
BACKFILL_END_ACCESS: "2026-12-02T03:00:00Z"   # access: its 02:00 hour crashed
# optional: BACKFILL_SUFFIX, BACKFILL_WORKERS (3), BACKFILL_DRY_RUN ("true")
```

**Keep `BACKFILL_SUFFIX` constant across the smoke and full runs; only change
`BACKFILL_RUN`.** Markers are keyed by type/suffix/hour, so a different suffix would
load the smoke hours a second time.

**Sequencing matters.** A completed `ClowdJobInvocation` is never rerun, so set the
parameters in the *same* app-interface MR that promotes the pulp-service ref that
introduces these Jobs (otherwise the default-labelled `-v1` invocations complete as
no-ops). Every run needs a new `BACKFILL_RUN` label: do a one-day `smoke` run first,
then a `full` run - no pulp-service change in between. Markers are keyed by
type/suffix/hour, so the full run skips the hours the smoke run already did.

Read-only progress checks (from the cluster or CloudWatch): the Jobs' pod logs print
`OK <type> <hour> rows=N` per window and a final `Done: ok=... failed=...` line; the
backup bucket holds `backfill/<type>/<suffix>/<HOUR>.done` markers.

## Rules that keep the data correct

* **`SUFFIX` must be unique per log group.** Snowpipe skips object paths it already
  loaded, so a replayed hour needs a different name than the CronJob's
  `pulp_content_rpm_<HOUR>.parquet`. Use `backfill` for `pulpp01ue1.pulp-prod` and
  `backfillcrc` for the old `crcp01ue1.pulp-prod` group. Both still match the pipe
  patterns (`pulp_content_rpm_.*.parquet`, ...).
* **Never replay hours Snowflake already holds from the same log group (this is the
  one guard the code cannot enforce; it only dedupes within a file)** - the rows
  would be loaded twice. The dedicated-cluster group (`pulpp01ue1.pulp-prod`) was never
  exported before 2026-12-02T02:00Z, so it is safe for the whole range. For the old
  group only replay hours with zero rows in Snowflake.
* Stop the range at the first hour the CronJobs already covered (`2026-12-02T02:00:00Z`),
  except `access`, whose 02:00 hour crashed 7 times (OOM at 1Gi) - end it at
  `2026-12-02T03:00:00Z`.
* CloudWatch retention is 90 days, so the oldest hours disappear daily.

## After the files land

1. Wait for `select system$pipe_status('SNOWPIPE_DB.PULP.PULP_<TYPE>_DOWNLOAD_LOGS_PIPE')`
   to show `pendingFileCount = 0` for every pipe.
2. `dbt run --full-refresh --select +path:models/marts` - the incremental staging
   filter `timestamp > max(event_timestamp)` drops every backfilled row otherwise.
3. Compare daily Snowflake counts against CloudWatch for a few sample days.

## Capacity

Each worker holds one hour in memory (access logs peak around 0.9-1.3 GB, the rest
less), so 3 workers need roughly 4 GB; the jobs ask for 6Gi. Lower `BACKFILL_WORKERS`
if a job reports OOM-killed windows.


Measured per busy hour from a laptop: maven ~40s, python ~70s, rpm ~90s, access ~105s
(12+ five-minute CloudWatch queries each). With 3 workers that is roughly 13-18 hours per
type for 2,160 hours; in-cluster should be faster. Four Jobs x 3 workers stays under the
30 concurrent Logs Insights queries limit shared with the hourly CronJobs, so raise
`BACKFILL_WORKERS` only with the memory limit.
