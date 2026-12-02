# Snowpipe backfill Job (PULP-2835)

One-shot replay of the hourly access/content log exports into the Snowpipe bucket.
Each Job runs the stock `export-*` CLI for every hour in `[START, END)`, uploads the
Parquet file to `s3://<dataverse bucket>/data/` (maven: `data/maven/`) as
`..._<HOUR>_<SUFFIX>.parquet`, copies it to the backup bucket and writes a
`backfill/<type>/<suffix>/<HOUR>.done` marker there. Reruns skip finished hours, so
a failed or killed Job is safe to rerun with the same parameters.

It is deliberately **not** in `clowdapp.yaml`: a `ClowdJobInvocation` cannot take
per-run parameters and would run on every deploy in every environment.

## Rules that keep the data correct

* **`SUFFIX` must be unique per log group.** Snowpipe skips object paths it already
  loaded, so a replayed hour needs a different name than the CronJob's
  `pulp_content_rpm_<HOUR>.parquet`. Use `backfill` for `pulpp01ue1.pulp-prod` and
  `backfillcrc` for the old `crcp01ue1.pulp-prod` group. Both still match the pipe
  patterns (`pulp_content_rpm_.*.parquet`, ...).
* **Never replay hours Snowflake already holds from the same log group** - the rows
  would be loaded twice. The dedicated-cluster group (`pulpp01ue1.pulp-prod`) was never
  exported before 2026-12-02T02:00Z, so it is safe for the whole range. For the old
  group only replay hours with zero rows in Snowflake.
* Stop `END` at the first hour the CronJobs already covered: `2026-12-02T02:00:00Z`,
  except `access`, whose 02:00 hour crashed 7 times (OOM at 1Gi) - use
  `2026-12-02T03:00:00Z` for it.
* CloudWatch retention is 90 days, so the oldest hours disappear daily.

## Run (pulp-prod on pulpp01ue1)

```bash
oc login --token=... --server=https://api.pulpp01ue1.ugjo.p3.openshiftapps.com:443   # token login
oc project pulp-prod

# once (and again after editing the script)
oc create configmap pulp-backfill-exports \
  --from-file=deploy/backfill/backfill_exports.py --dry-run=client -o yaml | oc apply -f -

# dry run: lists windows and checks markers, exports nothing
oc process -f deploy/backfill/job-template.yaml \
  -p CONTENT_TYPE=rpm -p LOG_GROUP=pulpp01ue1.pulp-prod \
  -p START=2026-12-01T00:00:00Z -p END=2026-12-01T06:00:00Z -p DRY_RUN=true -p RUN=dry | oc apply -f -

# smoke test one day, then check the objects in the Snowpipe bucket
oc process -f deploy/backfill/job-template.yaml \
  -p CONTENT_TYPE=rpm -p LOG_GROUP=pulpp01ue1.pulp-prod \
  -p START=2026-12-01T00:00:00Z -p END=2026-12-02T00:00:00Z -p RUN=smoke | oc apply -f -
oc logs -f job/backfill-rpm-smoke

# full range, dedicated-cluster group (one Job per type)
for t in python rpm maven; do
  oc process -f deploy/backfill/job-template.yaml \
    -p CONTENT_TYPE=$t -p LOG_GROUP=pulpp01ue1.pulp-prod \
    -p START=2026-09-03T00:00:00Z -p END=2026-12-02T02:00:00Z | oc apply -f -
done
oc process -f deploy/backfill/job-template.yaml \
  -p CONTENT_TYPE=access -p LOG_GROUP=pulpp01ue1.pulp-prod \
  -p START=2026-09-03T00:00:00Z -p END=2026-12-02T03:00:00Z | oc apply -f -
```

Jobs are named `<suffix>-<type>-<run>`. Delete one with `oc delete job <name>`; its markers
stay, so recreating it (same or new `-p RUN=`) resumes. Delete markers under `backfill/<type>/<suffix>/` in the backup bucket to force
a redo.

## After the files land

1. Wait for `select system$pipe_status('SNOWPIPE_DB.PULP.PULP_<TYPE>_DOWNLOAD_LOGS_PIPE')`
   to show `pendingFileCount = 0` for every pipe.
2. `dbt run --full-refresh --select +path:models/marts` - the incremental staging
   filter `timestamp > max(event_timestamp)` drops every backfilled row otherwise.
3. Compare daily Snowflake counts against CloudWatch for a few sample days.

## Capacity

Each window takes ~40s (12 five-minute CloudWatch queries). Four Jobs x 3 workers keeps
the account well under the 30 concurrent Logs Insights queries limit shared with the
hourly CronJobs. Expect roughly 8-12 hours for the full range.
