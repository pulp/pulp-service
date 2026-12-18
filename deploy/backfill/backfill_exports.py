#!/usr/bin/env python3
"""Replay hourly access/content log exports into the Snowpipe bucket (PULP-2835).

Runs in a pod with the same secrets as the ``export-*`` CronJobs. For every hourly
window in ``[BACKFILL_START, BACKFILL_END)`` it runs the stock exporter CLI, uploads
the Parquet file to the Snowpipe bucket under a ``_<suffix>`` filename (Snowpipe skips
paths it has already loaded, so the name must differ from the CronJob's), keeps a copy
in the backup bucket and records a ``.done`` marker there so reruns skip finished
windows.

Configuration is read from the environment:

  BACKFILL_CONTENT_TYPE   access | python | rpm | maven
  BACKFILL_LOG_GROUP      CloudWatch log group to read
  BACKFILL_START          hour-aligned ISO timestamp, inclusive (e.g. 2026-09-03T00:00:00Z)
  BACKFILL_END            hour-aligned ISO timestamp, exclusive
  BACKFILL_END_ACCESS     optional end for the access logs only; falls back to BACKFILL_END
  BACKFILL_HOURS          comma-separated list of hour-aligned ISO timestamps (alternative to START/END)
  BACKFILL_SUFFIX         filename suffix, e.g. "backfill" (must be unique per log group)
  BACKFILL_WORKERS        concurrent windows (default 3)
  BACKFILL_DRY_RUN        "true" lists work and skips export/upload
  AWS_REGION, S3_BUCKET_NAME, S3_BUCKET_PREFIX, S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY,
  BACKUP_S3_BUCKET_NAME, BACKUP_S3_ACCESS_KEY_ID, BACKUP_S3_SECRET_ACCESS_KEY
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

CONTENT_TYPES = ("access", "python", "rpm", "maven")
EXPORT_ATTEMPTS = 3
EXPORT_TIMEOUT_SECONDS = 1800


def parse_hour(value):
    """Parse an ISO timestamp and require it to sit exactly on an hour boundary."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    if (parsed.minute, parsed.second, parsed.microsecond) != (0, 0, 0):
        raise ValueError(f"{value!r} is not aligned to an hour boundary")
    return parsed


def hourly_windows(start, end):
    """Yield the start of every hour in [start, end)."""
    current = start
    while current < end:
        yield current
        current += timedelta(hours=1)


def parse_hours(value):
    """Parse a comma-separated list of hour-aligned ISO timestamps, sorted and deduplicated."""
    tokens = [token.strip() for token in value.split(",") if token.strip()]
    if not tokens:
        raise ValueError("BACKFILL_HOURS must contain at least one timestamp")
    return sorted({parse_hour(token) for token in tokens})


def timestamp_label(hour):
    return hour.strftime("%Y%m%dT%H0000Z")


def parse_bucket_uri(value, prefix=""):
    """Split the configured bucket value into (bucket, key prefix).

    The dataverse secret stores the bucket and the key prefix in one value
    (``dataverse-prod-snowpipe/source-prod-pulp``), exactly as the production CronJobs
    rely on when they build ``s3://<bucket>/<prefix>/<file>``: ``upload-parquet`` takes
    the first segment as the bucket. boto3 needs the same split.
    """
    bucket, _, base = value.strip("/").partition("/")
    parts = [part for part in (base.strip("/"), prefix.strip("/")) if part]
    return bucket, "/".join(parts)


def snowpipe_key(content_type, hour, suffix, prefix):
    """Object key for the Snowpipe bucket, matching the CronJob layout plus the suffix."""
    label = timestamp_label(hour)
    prefix = prefix.strip("/")
    if content_type == "access":
        name = f"pulp_access_logs_{label}_{suffix}.parquet"
        subdir = ""
    else:
        name = f"pulp_content_{content_type}_{label}_{suffix}.parquet"
        subdir = "maven/" if content_type == "maven" else ""
    return "/".join(part for part in (prefix, subdir.rstrip("/"), name) if part)


def backup_key(content_type, hour, suffix):
    label = timestamp_label(hour)
    return f"backfill/{content_type}/{suffix}/{label}.parquet"


def marker_key(content_type, hour, suffix):
    label = timestamp_label(hour)
    return f"backfill/{content_type}/{suffix}/{label}.done"


def export_command(content_type, log_group, hour, output_path, region):
    start = hour.strftime("%Y-%m-%dT%H:00:00Z")
    end = hour.strftime("%Y-%m-%dT%H:59:59Z")
    common = [
        "--cloudwatch-group",
        log_group,
        "--start-time",
        start,
        "--end-time",
        end,
        "--output-path",
        output_path,
        "--aws-region",
        region,
    ]
    if content_type == "access":
        return ["export-access-logs", *common]
    return ["export-content-logs", *common, "--content-type", content_type]


def s3_client(access_key, secret_key):
    import boto3

    return boto3.client(
        "s3", aws_access_key_id=access_key, aws_secret_access_key=secret_key
    )


_thread_clients = threading.local()


def thread_clients(cfg):
    """One pair of S3 clients per worker thread.

    boto3 clients are not thread-safe, and building them per window would throw away
    the connection pool for every hour.
    """
    want = (cfg.keys, cfg.backup_keys)
    cached = getattr(_thread_clients, "pair", None)
    if cached is None or cached[0] != want:
        cached = (want, s3_client(*cfg.keys), s3_client(*cfg.backup_keys))
        _thread_clients.pair = cached
    return cached[1], cached[2]


def object_exists(client, bucket, key):
    from botocore.exceptions import ClientError

    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def parquet_rows(path):
    """Number of rows in a Parquet file, without loading it into memory."""
    import pyarrow.parquet as pq

    return pq.ParquetFile(path).metadata.num_rows


class Config:
    def __init__(self, env):
        self.content_type = env["BACKFILL_CONTENT_TYPE"]
        if self.content_type not in CONTENT_TYPES:
            raise ValueError(f"BACKFILL_CONTENT_TYPE must be one of {CONTENT_TYPES}")
        self.log_group = env["BACKFILL_LOG_GROUP"]
        raw_hours = env.get("BACKFILL_HOURS", "").strip()
        raw_start = env.get("BACKFILL_START", "").strip()
        raw_end = env.get("BACKFILL_END", "").strip()
        if raw_hours and (raw_start or raw_end):
            raise ValueError(
                "Set either BACKFILL_HOURS or BACKFILL_START/BACKFILL_END, not both"
            )
        if raw_hours:
            self.hours = parse_hours(raw_hours)
            self.start = self.hours[0]
            self.end = self.hours[-1] + timedelta(hours=1)
        elif raw_start or raw_end:
            self.start = parse_hour(raw_start)
            end = raw_end
            if self.content_type == "access" and env.get("BACKFILL_END_ACCESS"):
                end = env["BACKFILL_END_ACCESS"]
            self.end = parse_hour(end)
            if self.end <= self.start:
                raise ValueError("BACKFILL_END must be after BACKFILL_START")
            self.hours = list(hourly_windows(self.start, self.end))
        else:
            self.start = None
            self.end = None
            self.hours = []
        self.suffix = env["BACKFILL_SUFFIX"]
        self.workers = int(env.get("BACKFILL_WORKERS", "3"))
        self.dry_run = env.get("BACKFILL_DRY_RUN", "false").lower() == "true"
        self.region = env.get("AWS_REGION", "us-east-1")
        self.bucket, self.prefix = parse_bucket_uri(
            env["S3_BUCKET_NAME"], env.get("S3_BUCKET_PREFIX", "data")
        )
        self.keys = (env["S3_ACCESS_KEY_ID"], env["S3_SECRET_ACCESS_KEY"])
        self.backup_bucket = parse_bucket_uri(env["BACKUP_S3_BUCKET_NAME"])[0]
        self.backup_keys = (
            env["BACKUP_S3_ACCESS_KEY_ID"],
            env["BACKUP_S3_SECRET_ACCESS_KEY"],
        )


def run_export(cfg, hour, local_file):
    """Run the exporter CLI with retries. Returns True when it exited cleanly."""
    command = export_command(
        cfg.content_type, cfg.log_group, hour, local_file, cfg.region
    )
    for attempt in range(1, EXPORT_ATTEMPTS + 1):
        # A failed attempt can leave a truncated file behind; never hand it to the uploader.
        if os.path.exists(local_file):
            os.unlink(local_file)
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=EXPORT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            result = None
        if result is not None and result.returncode == 0:
            return True
        detail = "timeout" if result is None else result.stderr.strip()[-300:]
        print(
            f"RETRY {cfg.content_type} {timestamp_label(hour)} "
            f"attempt {attempt}/{EXPORT_ATTEMPTS}: {detail}",
            flush=True,
        )
        if attempt < EXPORT_ATTEMPTS:
            time.sleep(15 * attempt)
    return False


def process_window(cfg, hour):
    label = timestamp_label(hour)
    snowpipe, backup = thread_clients(cfg)
    marker = marker_key(cfg.content_type, hour, cfg.suffix)

    if object_exists(backup, cfg.backup_bucket, marker):
        return label, "skip", 0
    if cfg.dry_run:
        return label, "dry-run", 0

    with tempfile.TemporaryDirectory() as tmp:
        local_file = os.path.join(tmp, f"{cfg.content_type}_{label}.parquet")
        if not run_export(cfg, hour, local_file):
            raise RuntimeError("exporter failed")

        rows = 0
        if os.path.exists(local_file):
            rows = parquet_rows(local_file)
            if rows == 0:
                print(
                    f"EMPTY {cfg.content_type} {label}: archiving an empty file, "
                    f"skipping the Snowpipe upload",
                    flush=True,
                )
            # Archive before publishing: a backup failure must not leave a file that
            # Snowpipe ingested but nothing recorded.
            backup.upload_file(
                local_file,
                cfg.backup_bucket,
                backup_key(cfg.content_type, hour, cfg.suffix),
            )
            if rows:
                snowpipe.upload_file(
                    local_file,
                    cfg.bucket,
                    snowpipe_key(cfg.content_type, hour, cfg.suffix, cfg.prefix),
                )

        body = json.dumps({"rows": rows, "log_group": cfg.log_group})
        backup.put_object(Bucket=cfg.backup_bucket, Key=marker, Body=body.encode())
    return label, "ok", rows


def main(env=None):
    cfg = Config(env if env is not None else os.environ)
    hours = cfg.hours
    if not hours:
        print(
            f"Skipping {cfg.content_type}: neither BACKFILL_HOURS nor BACKFILL_START/BACKFILL_END configured",
            flush=True,
        )
        return 0
    print(
        f"Backfill {cfg.content_type} from {cfg.log_group}: {len(hours)} windows "
        f"({hours[0].isoformat()} .. {hours[-1].isoformat()}) suffix={cfg.suffix} "
        f"workers={cfg.workers} dry_run={cfg.dry_run}",
        flush=True,
    )

    counts = {"ok": 0, "skip": 0, "dry-run": 0}
    total_rows = 0
    failures = []
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        futures = {pool.submit(process_window, cfg, hour): hour for hour in hours}
        for future in as_completed(futures):
            label = timestamp_label(futures[future])
            try:
                _, status, rows = future.result()
            except Exception as exc:  # keep going; report at the end
                failures.append(label)
                print(f"FAIL {cfg.content_type} {label}: {exc}", flush=True)
                continue
            counts[status] += 1
            total_rows += rows
            if status == "ok":
                print(f"OK   {cfg.content_type} {label} rows={rows}", flush=True)

    print(
        f"Done: ok={counts['ok']} skipped={counts['skip']} dry_run={counts['dry-run']} "
        f"failed={len(failures)} rows_exported={total_rows}",
        flush=True,
    )
    if failures:
        print("Failed windows (rerun the job to retry): " + " ".join(sorted(failures)))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
