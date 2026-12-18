from datetime import datetime, timezone

import pytest

import backfill_exports as bf

UTC = timezone.utc


def test_parse_hour_requires_alignment():
    assert bf.parse_hour("2026-09-03T00:00:00Z") == datetime(2026, 9, 3, tzinfo=UTC)
    with pytest.raises(ValueError):
        bf.parse_hour("2026-09-03T00:30:00Z")


def test_hourly_windows_end_exclusive():
    start = bf.parse_hour("2026-12-01T22:00:00Z")
    end = bf.parse_hour("2026-12-02T02:00:00Z")
    hours = list(bf.hourly_windows(start, end))
    assert [h.hour for h in hours] == [22, 23, 0, 1]


def test_full_range_window_count():
    start = bf.parse_hour("2026-09-03T00:00:00Z")
    end = bf.parse_hour("2026-12-02T02:00:00Z")
    assert len(list(bf.hourly_windows(start, end))) == 90 * 24 + 2


def test_keys_match_cronjob_layout_with_suffix():
    hour = datetime(2026, 9, 15, 12, tzinfo=UTC)
    assert (
        bf.snowpipe_key("rpm", hour, "backfill", "data")
        == "data/pulp_content_rpm_20260915T120000Z_backfill.parquet"
    )
    assert (
        bf.snowpipe_key("access", hour, "backfill", "/data/")
        == "data/pulp_access_logs_20260915T120000Z_backfill.parquet"
    )
    assert (
        bf.snowpipe_key("maven", hour, "backfillcrc", "data")
        == "data/maven/pulp_content_maven_20260915T120000Z_backfillcrc.parquet"
    )


def test_suffix_keeps_pipe_pattern_match():
    import re

    hour = datetime(2026, 9, 15, 12, tzinfo=UTC)
    name = bf.snowpipe_key("python", hour, "backfill", "data").split("/")[-1]
    assert re.fullmatch(r"pulp_content_python_.*.parquet", name)


def test_export_commands():
    hour = datetime(2026, 9, 15, 12, tzinfo=UTC)
    access = bf.export_command("access", "g", hour, "/tmp/x", "us-east-1")
    assert access[0] == "export-access-logs"
    assert "--content-type" not in access
    rpm = bf.export_command("rpm", "g", hour, "/tmp/x", "us-east-1")
    assert rpm[0] == "export-content-logs"
    assert rpm[rpm.index("--content-type") + 1] == "rpm"
    assert rpm[rpm.index("--start-time") + 1] == "2026-09-15T12:00:00Z"
    assert rpm[rpm.index("--end-time") + 1] == "2026-09-15T12:59:59Z"


def test_markers_are_per_group_suffix():
    hour = datetime(2026, 9, 15, 12, tzinfo=UTC)
    assert bf.marker_key("rpm", hour, "backfill") != bf.marker_key(
        "rpm", hour, "backfillcrc"
    )


@pytest.fixture(autouse=True)
def _reset_s3_client_cache():
    """The per-thread client cache must not leak between tests."""
    bf._thread_clients.pair = None
    yield
    bf._thread_clients.pair = None


def _env():
    return {
        "BACKFILL_CONTENT_TYPE": "rpm",
        "BACKFILL_LOG_GROUP": "pulpp01ue1.pulp-prod",
        "BACKFILL_START": "2026-09-03T00:00:00Z",
        "BACKFILL_END": "2026-09-03T03:00:00Z",
        "BACKFILL_SUFFIX": "backfill",
        "S3_BUCKET_NAME": "snowpipe",
        "S3_ACCESS_KEY_ID": "a",
        "S3_SECRET_ACCESS_KEY": "b",
        "BACKUP_S3_BUCKET_NAME": "backup",
        "BACKUP_S3_ACCESS_KEY_ID": "c",
        "BACKUP_S3_SECRET_ACCESS_KEY": "d",
    }


class FakeS3:
    def __init__(self, store):
        self.store = store

    def head_object(self, Bucket, Key):
        from botocore.exceptions import ClientError

        if (Bucket, Key) not in self.store:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    def upload_file(self, path, bucket, key):
        self.store[(bucket, key)] = open(path, "rb").read()

    def put_object(self, Bucket, Key, Body):
        self.store[(Bucket, Key)] = Body


def _config():
    return bf.Config(_env())


def test_process_window_uploads_marks_and_resumes(monkeypatch):
    pytest.importorskip("botocore")
    store = {}
    monkeypatch.setattr(bf, "s3_client", lambda *_: FakeS3(store))
    monkeypatch.setattr(bf, "parquet_rows", lambda _path: 42)
    calls = []

    def fake_export(cfg, hour, local_file):
        calls.append(hour)
        if hour.hour != 1:  # hour 01 has no data -> no file written
            open(local_file, "wb").write(b"parquet")
        return True

    monkeypatch.setattr(bf, "run_export", fake_export)
    cfg = _config()
    hours = list(bf.hourly_windows(cfg.start, cfg.end))

    results = [bf.process_window(cfg, h) for h in hours]
    assert [r[1:] for r in results] == [("ok", 42), ("ok", 0), ("ok", 42)]
    assert (
        "snowpipe",
        "data/pulp_content_rpm_20260903T000000Z_backfill.parquet",
    ) in store
    assert ("backup", "backfill/rpm/backfill/20260903T000000Z.parquet") in store
    # empty hour still gets a marker but no parquet
    assert ("backup", "backfill/rpm/backfill/20260903T010000Z.done") in store
    assert not any("T010000Z_backfill" in k for _, k in store)

    # rerun: everything is skipped, nothing is exported again
    calls.clear()
    assert [bf.process_window(cfg, h)[1] for h in hours] == ["skip"] * 3
    assert calls == []


def test_process_window_failure_leaves_no_marker(monkeypatch):
    pytest.importorskip("botocore")
    store = {}
    monkeypatch.setattr(bf, "s3_client", lambda *_: FakeS3(store))
    monkeypatch.setattr(bf, "run_export", lambda *_: False)
    cfg = _config()
    with pytest.raises(RuntimeError):
        bf.process_window(cfg, cfg.start)
    assert store == {}


def _clowdapp():
    import pathlib

    import yaml

    path = pathlib.Path(__file__).resolve().parent.parent / "clowdapp.yaml"
    return yaml.safe_load(path.read_text())


def test_clowdapp_configmap_matches_script():
    import pathlib

    template = _clowdapp()
    configmap = next(
        o
        for o in template["objects"]
        if o["kind"] == "ConfigMap" and o["metadata"]["name"] == "pulp-backfill-exports"
    )
    script = (
        pathlib.Path(__file__).resolve().parent / "backfill_exports.py"
    ).read_text()
    assert configmap["data"]["backfill_exports.py"] == script, (
        "ConfigMap in clowdapp.yaml is out of sync with deploy/backfill/backfill_exports.py"
    )


def test_clowdapp_backfill_jobs_are_wired_and_prod_gated():
    template = _clowdapp()
    app = next(o for o in template["objects"] if o["kind"] == "ClowdApp")
    jobs = {
        j["name"]: j
        for j in app["spec"]["jobs"]
        if j["name"].startswith("backfill-snowpipe-")
    }
    assert sorted(jobs) == [
        f"backfill-snowpipe-{t}-${{BACKFILL_RUN}}" for t in sorted(bf.CONTENT_TYPES)
    ]

    invocations = {
        o["metadata"]["name"]: o["spec"]["jobs"]
        for o in template["objects"]
        if o["kind"] == "ClowdJobInvocation"
        and o["metadata"]["name"].startswith("backfill-")
    }
    assert invocations == {name: [name] for name in jobs}

    params = {p["name"]: p for p in template["parameters"]}
    # empty log group => the jobs exit 0 before installing anything (non-prod environments)
    assert params["BACKFILL_LOG_GROUP"]["value"] == ""
    assert params["BACKFILL_RUN"]["value"] == "v1"
    for job in jobs.values():
        script = job["podSpec"]["args"][0]
        assert 'if [ -z "${BACKFILL_LOG_GROUP:-}" ]' in script
        # every secret is optional so a namespace without them still runs the no-op path
        for env in job["podSpec"]["env"]:
            ref = (env.get("valueFrom") or {}).get("secretKeyRef")
            if ref:
                assert ref["optional"] is True, env["name"]
        # ... and the script fails fast on the ones it cannot work without
        for var in (
            "AWS_ACCESS_KEY_ID",
            "S3_BUCKET_NAME",
            "PYPI_PASSWORD",
            "BACKUP_S3_SECRET_ACCESS_KEY",
        ):
            assert f': "${{{var}:?}}"' in script, var
        assert job["restartPolicy"] == "Never"


def test_backup_copy_is_written_before_the_snowpipe_upload(monkeypatch):
    """A crash must never leave a file Snowpipe ingested with no archived copy."""
    pytest.importorskip("botocore")
    order = []

    class RecordingS3(FakeS3):
        def __init__(self, store, label):
            super().__init__(store)
            self.label = label

        def upload_file(self, path, bucket, key):
            order.append((self.label, "upload"))
            super().upload_file(path, bucket, key)

        def put_object(self, Bucket, Key, Body):
            order.append((self.label, "marker"))
            super().put_object(Bucket=Bucket, Key=Key, Body=Body)

    store = {}
    monkeypatch.setattr(
        bf,
        "s3_client",
        lambda *a: RecordingS3(store, "backup" if a[0] == "c" else "snowpipe"),
    )
    monkeypatch.setattr(bf, "parquet_rows", lambda _path: 7)
    monkeypatch.setattr(
        bf, "run_export", lambda cfg, hour, path: bool(open(path, "wb").write(b"x"))
    )

    cfg = bf.Config({**_env(), "BACKFILL_END": "2026-09-03T01:00:00Z"})
    bf.process_window(cfg, cfg.start)

    assert order == [("backup", "upload"), ("snowpipe", "upload"), ("backup", "marker")]


def test_empty_export_marks_the_hour_without_uploading(monkeypatch):
    pytest.importorskip("botocore")
    store = {}
    uploads = []
    monkeypatch.setattr(bf, "s3_client", lambda *_: FakeS3(store))
    monkeypatch.setattr(bf, "parquet_rows", lambda _path: 0)
    monkeypatch.setattr(
        bf, "run_export", lambda cfg, hour, path: bool(open(path, "wb").write(b"x"))
    )

    def record(path, bucket, key):
        uploads.append((bucket, key))

    monkeypatch.setattr(
        FakeS3, "upload_file", lambda self, path, bucket, key: record(path, bucket, key)
    )

    cfg = bf.Config({**_env(), "BACKFILL_END": "2026-09-03T01:00:00Z"})
    label, status, rows = bf.process_window(cfg, cfg.start)

    assert (status, rows) == ("ok", 0)
    assert uploads == [("backup", "backfill/rpm/backfill/20260903T000000Z.parquet")]
    assert ("backup", "backfill/rpm/backfill/20260903T000000Z.done") in store


def test_retry_deletes_a_partial_file_before_the_next_attempt(monkeypatch, tmp_path):
    partial = tmp_path / "x.parquet"
    seen = []

    def fake_run(cmd, capture_output, text, timeout):
        seen.append(partial.exists())
        partial.write_bytes(b"truncated from the previous attempt")

        class R:
            returncode = 1
            stderr = "boom"

        return R()

    monkeypatch.setattr(bf.subprocess, "run", fake_run)
    monkeypatch.setattr(bf.time, "sleep", lambda _s: None)
    cfg = bf.Config(_env())

    assert bf.run_export(cfg, cfg.start, str(partial)) is False
    # first attempt sees no file, the two retries must not see the leftover
    assert seen == [False, False, False]


def test_end_of_range_falls_back_and_applies_to_access_only():
    env = {
        **_env(),
        "BACKFILL_START": "2026-09-03T00:00:00Z",
        "BACKFILL_END": "2026-09-04T00:00:00Z",
    }
    rpm = bf.Config(env)
    assert rpm.end == bf.parse_hour("2026-09-04T00:00:00Z")

    access_fallback = bf.Config({**env, "BACKFILL_CONTENT_TYPE": "access"})
    assert access_fallback.end == rpm.end

    access_override = bf.Config(
        {
            **env,
            "BACKFILL_CONTENT_TYPE": "access",
            "BACKFILL_END_ACCESS": "2026-09-05T00:00:00Z",
        }
    )
    assert access_override.end == bf.parse_hour("2026-09-05T00:00:00Z")

    # the override is ignored for the content types
    assert (
        bf.Config({**env, "BACKFILL_END_ACCESS": "2026-09-05T00:00:00Z"}).end == rpm.end
    )


def test_snowpipe_key_without_prefix_has_no_leading_slash():
    hour = datetime(2026, 9, 15, 12, tzinfo=UTC)
    assert (
        bf.snowpipe_key("rpm", hour, "backfill", "")
        == "pulp_content_rpm_20260915T120000Z_backfill.parquet"
    )
    assert (
        bf.snowpipe_key("maven", hour, "backfill", "/")
        == "maven/pulp_content_maven_20260915T120000Z_backfill.parquet"
    )


def test_parse_bucket_uri_splits_the_dataverse_value():
    # the dataverse secret holds "<bucket>/<key prefix>" (see the CronJob s3:// URIs)
    assert bf.parse_bucket_uri("dataverse-prod-snowpipe/source-prod-pulp", "data") == (
        "dataverse-prod-snowpipe",
        "source-prod-pulp/data",
    )
    assert bf.parse_bucket_uri(
        "/dataverse-prod-snowpipe/source-prod-pulp/", "/data/"
    ) == (
        "dataverse-prod-snowpipe",
        "source-prod-pulp/data",
    )
    # a plain bucket name keeps working, with and without a prefix
    assert bf.parse_bucket_uri("pulp-prod-dataverse-s3") == (
        "pulp-prod-dataverse-s3",
        "",
    )
    assert bf.parse_bucket_uri("bucket", "data") == ("bucket", "data")
    assert bf.parse_bucket_uri("bucket/") == ("bucket", "")


def test_config_uses_the_split_bucket_and_prefix():
    cfg = bf.Config(
        {
            **_env(),
            "S3_BUCKET_NAME": "dataverse-prod-snowpipe/source-prod-pulp",
            "S3_BUCKET_PREFIX": "data",
        }
    )
    assert (cfg.bucket, cfg.prefix) == (
        "dataverse-prod-snowpipe",
        "source-prod-pulp/data",
    )
    hour = bf.parse_hour("2026-11-20T07:00:00Z")
    assert (
        bf.snowpipe_key("rpm", hour, "backfill", cfg.prefix)
        == "source-prod-pulp/data/pulp_content_rpm_20261120T070000Z_backfill.parquet"
    )
    assert (
        bf.snowpipe_key("maven", hour, "backfill", cfg.prefix)
        == "source-prod-pulp/data/maven/pulp_content_maven_20261120T070000Z_backfill.parquet"
    )


def test_parse_hours_sorts_deduplicates_and_validates():
    hours = bf.parse_hours(
        " 2026-12-10T15:00:00Z , 2026-12-10T13:00:00Z, 2026-12-10T15:00:00Z "
    )
    assert [h.hour for h in hours] == [13, 15]
    with pytest.raises(ValueError):
        bf.parse_hours(" , ")
    with pytest.raises(ValueError):
        bf.parse_hours("2026-12-10T13:30:00Z")


def test_config_explicit_hours_and_mutual_exclusivity():
    env = _env()
    env.pop("BACKFILL_START")
    env.pop("BACKFILL_END")
    env["BACKFILL_HOURS"] = "2026-12-10T15:00:00Z,2026-12-10T13:00:00Z"
    cfg = bf.Config(env)
    assert [h.hour for h in cfg.hours] == [13, 15]

    with pytest.raises(ValueError, match="not both"):
        bf.Config({**_env(), "BACKFILL_HOURS": "2026-12-10T13:00:00Z"})


def test_main_skips_when_neither_hours_nor_range_configured():
    env = _env()
    env.pop("BACKFILL_START")
    env.pop("BACKFILL_END")
    assert bf.main(env) == 0


def test_clowdapp_export_cronjobs_derive_target_hour_from_job_name():
    import re
    import subprocess
    from datetime import timedelta

    template = _clowdapp()
    app = next(o for o in template["objects"] if o["kind"] == "ClowdApp")
    cronjobs = [j for j in app["spec"]["jobs"] if j["name"].startswith("export-")]
    assert len(cronjobs) == 4

    # Use a scheduled epoch-minute 2 hours ago so it differs from wall-clock fallback
    # while remaining within the 7-day sanity window.
    now_hour = datetime.now(tz=UTC).replace(minute=0, second=0, microsecond=0)
    sched_dt = now_hour - timedelta(hours=2) + timedelta(minutes=35)
    epoch_min = int(sched_dt.timestamp()) // 60
    expected_ts = (sched_dt.replace(minute=0) - timedelta(hours=1)).strftime(
        "%Y%m%dT%H0000Z"
    )
    current_fallback_ts = (now_hour - timedelta(hours=1)).strftime("%Y%m%dT%H0000Z")
    assert expected_ts != current_fallback_ts

    for job in cronjobs:
        envs = {e["name"]: e for e in job["podSpec"]["env"]}
        assert envs["JOB_NAME"]["valueFrom"]["fieldRef"]["fieldPath"] == (
            "metadata.labels['job-name']"
        )
        script = job["podSpec"]["args"][0]
        assert "timeout -k 30 120 pip install uv" in script
        assert "timeout -k 30 180 uv pip install" in script

        # Extract and execute the actual target-hour block from the template script.
        match = re.search(
            r"(NOW_EPOCH=.*?TIMESTAMP=\$\(date -u -d \"@\$\{TARGET_EPOCH\}\" '\+%Y%m%dT%H0000Z'\))",
            script,
            re.DOTALL,
        )
        assert match is not None, f"target-hour block missing from {job['name']}"
        extracted = match.group(1) + '\necho "${TIMESTAMP}"\n'

        out = subprocess.check_output(
            ["bash", "-c", extracted],
            env={
                "JOB_NAME": f"pulp-{job['name']}-{epoch_min}",
                "PATH": "/usr/bin:/bin",
            },
            text=True,
        ).strip()
        assert out == expected_ts

        # Manual job name (even ending in 7+ digits) falls back to wall-clock hour - 1h.
        out_manual = subprocess.check_output(
            ["bash", "-c", extracted],
            env={"JOB_NAME": "manual-test-1234567", "PATH": "/usr/bin:/bin"},
            text=True,
        ).strip()
        assert out_manual == current_fallback_ts
