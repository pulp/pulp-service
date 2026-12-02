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
    return bf.Config(
        {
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
    )


def test_process_window_uploads_marks_and_resumes(monkeypatch):
    pytest.importorskip("botocore")
    store = {}
    monkeypatch.setattr(bf, "s3_client", lambda *_: FakeS3(store))
    monkeypatch.setattr(bf, "dedupe_parquet", lambda _path: 42)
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
        assert 'if [ -z "$BACKFILL_LOG_GROUP" ]' in job["podSpec"]["args"][0]
        assert job["restartPolicy"] == "Never"


def test_dedupe_parquet_drops_exact_duplicates_only(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    rows = [
        {"timestamp": 3, "artifact_path": "/a", "status_code": 302},
        {"timestamp": 1, "artifact_path": "/a", "status_code": 302},
        {
            "timestamp": 1,
            "artifact_path": "/a",
            "status_code": 302,
        },  # boundary duplicate
        {
            "timestamp": 1,
            "artifact_path": "/a",
            "status_code": 304,
        },  # same event, different row
        {"timestamp": 2, "artifact_path": None, "status_code": 200},
        {
            "timestamp": 2,
            "artifact_path": None,
            "status_code": 200,
        },  # duplicate with nulls
    ]
    path = tmp_path / "x.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)

    assert bf.dedupe_parquet(str(path)) == 4

    out = pq.read_table(path)
    assert out.num_rows == 4
    assert out.column_names == ["timestamp", "artifact_path", "status_code"]
    assert out["timestamp"].to_pylist() == sorted(out["timestamp"].to_pylist())


def test_dedupe_parquet_leaves_clean_files_untouched(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    path = tmp_path / "x.parquet"
    pq.write_table(pa.Table.from_pylist([{"timestamp": 2}, {"timestamp": 1}]), path)
    before = path.read_bytes()

    assert bf.dedupe_parquet(str(path)) == 2
    assert path.read_bytes() == before


def test_dedupe_parquet_with_production_column_types(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    from datetime import datetime

    schema = pa.schema(
        [
            ("timestamp", pa.timestamp("ns")),
            ("domain", pa.string()),
            ("artifact_size", pa.int64()),
            ("status_code", pa.int16()),
            ("cache_hit", pa.bool_()),
            ("org_id", pa.string()),
            ("epoch", pa.int32()),
        ]
    )
    boundary = datetime(2026, 11, 20, 14, 2, 30, 924000)
    rows = [
        {
            "timestamp": boundary,
            "domain": "d",
            "artifact_size": 5,
            "status_code": 302,
            "cache_hit": None,
            "org_id": None,
            "epoch": 0,
        },
        {
            "timestamp": boundary,
            "domain": "d",
            "artifact_size": 5,
            "status_code": 302,
            "cache_hit": None,
            "org_id": None,
            "epoch": 0,
        },  # boundary duplicate (nulls)
        {
            "timestamp": datetime(2026, 11, 20, 14, 0, 0),
            "domain": "d",
            "artifact_size": None,
            "status_code": 304,
            "cache_hit": True,
            "org_id": "1",
            "epoch": 1,
        },
    ]
    path = tmp_path / "x.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)

    assert bf.dedupe_parquet(str(path)) == 2

    out = pq.read_table(path)
    assert out.schema.equals(schema)
    assert out["timestamp"].to_pylist() == sorted(out["timestamp"].to_pylist())
