"""Tests for streaming Parquet row-group export."""

from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq
import pytest


pytestmark = pytest.mark.unit


def test_streaming_writer_writes_multiple_row_groups_and_matches_single_table(
    sample_cloudwatch_results, tmp_path
):
    from pulp_access_logs_exporter.cloudwatch import convert_to_arrow_table
    from pulp_access_logs_exporter.writer import (
        SCHEMA,
        StreamingParquetWriter,
        write_parquet,
    )

    streamed_path = str(tmp_path / "streamed.parquet")
    single_path = str(tmp_path / "single.parquet")

    with StreamingParquetWriter(streamed_path, SCHEMA) as writer:
        writer.write_table(convert_to_arrow_table([sample_cloudwatch_results[0]]))
        # Empty middle chunk must be ignored without breaking the stream.
        writer.write_table(convert_to_arrow_table([]))
        writer.write_table(convert_to_arrow_table([sample_cloudwatch_results[1]]))

    assert writer.rows_written == 2
    pf = pq.ParquetFile(streamed_path)
    assert pf.num_row_groups == 2

    write_parquet(convert_to_arrow_table(sample_cloudwatch_results), single_path)
    streamed_table = pq.read_table(streamed_path)
    single_table = pq.read_table(single_path)
    assert streamed_table.schema == single_table.schema
    assert streamed_table.to_pylist() == single_table.to_pylist()


def test_streaming_writer_zero_rows_leaves_no_output_file(tmp_path):
    from pulp_access_logs_exporter.cloudwatch import convert_to_arrow_table
    from pulp_access_logs_exporter.writer import SCHEMA, StreamingParquetWriter

    output = tmp_path / "empty.parquet"
    with StreamingParquetWriter(str(output), SCHEMA) as writer:
        writer.write_table(convert_to_arrow_table([]))

    assert writer.rows_written == 0
    assert not output.exists()
    assert list(tmp_path.iterdir()) == []


def test_streaming_writer_cleans_up_on_error(sample_cloudwatch_results, tmp_path):
    from pulp_access_logs_exporter.cloudwatch import (
        CloudWatchTruncationError,
        convert_to_arrow_table,
    )
    from pulp_access_logs_exporter.writer import SCHEMA, StreamingParquetWriter

    output = tmp_path / "failed.parquet"
    with pytest.raises(CloudWatchTruncationError):
        with StreamingParquetWriter(str(output), SCHEMA) as writer:
            writer.write_table(convert_to_arrow_table([sample_cloudwatch_results[0]]))
            raise CloudWatchTruncationError("mid-hour failure")

    assert not output.exists()
    assert list(tmp_path.iterdir()) == []


def test_streaming_writer_s3_uploads_only_on_clean_exit(
    sample_cloudwatch_results, monkeypatch
):
    from pulp_access_logs_exporter.cloudwatch import convert_to_arrow_table
    from pulp_access_logs_exporter.writer import SCHEMA, StreamingParquetWriter

    uploads = []
    monkeypatch.setattr(
        "pulp_access_logs_exporter.writer.upload_file",
        lambda src, dst, s3_credentials=None: uploads.append(
            (pq.ParquetFile(src).metadata.num_rows, dst, s3_credentials)
        ),
    )

    with StreamingParquetWriter(
        "s3://bucket/key.parquet", SCHEMA, s3_credentials={"access_key": "a"}
    ) as writer:
        writer.write_table(convert_to_arrow_table(sample_cloudwatch_results))

    assert uploads == [(2, "s3://bucket/key.parquet", {"access_key": "a"})]

    uploads.clear()
    with pytest.raises(RuntimeError):
        with StreamingParquetWriter("s3://bucket/key.parquet", SCHEMA) as writer:
            writer.write_table(convert_to_arrow_table(sample_cloudwatch_results))
            raise RuntimeError("boom")
    assert uploads == []


def test_fetch_cloudwatch_logs_streams_chunks_when_on_chunk_provided(monkeypatch):
    from pulp_access_logs_exporter import cloudwatch

    chunks_in = [
        [{"@timestamp": "2026-06-01T00:00:00Z", "id": "1"}],
        [],
        [{"@timestamp": "2026-06-01T00:10:00Z", "id": "2"}],
    ]
    seen = []

    monkeypatch.setattr("boto3.client", lambda *a, **kw: object())
    call_idx = {"i": 0}

    def fake_fetch_chunk(*_a, **_kw):
        i = call_idx["i"]
        call_idx["i"] += 1
        return chunks_in[i] if i < len(chunks_in) else []

    monkeypatch.setattr(cloudwatch, "_fetch_chunk", fake_fetch_chunk)

    ret = cloudwatch.fetch_cloudwatch_logs(
        log_group="/g",
        query="fields @timestamp",
        start_time=1780272000,
        end_time=1780272899,  # 15 minutes -> 3 chunks
        on_chunk=seen.append,
    )
    assert ret == []
    assert seen == [chunks_in[0], chunks_in[2]]


def test_fetch_chunk_streams_subdivided_leaves_individually(monkeypatch):
    from datetime import datetime, timezone
    from pulp_access_logs_exporter import cloudwatch

    seen = []
    start = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    end = datetime(2026, 6, 1, 0, 5, tzinfo=timezone.utc)

    def fake_exec(_client, _lg, _q, s, e):
        if e - s > 200:
            return {
                "results": [[{"field": "@timestamp", "value": "x"}]],
                "statistics": {"recordsMatched": 15000},
            }
        return {
            "results": [[{"field": "@timestamp", "value": f"{s}-{e}"}]],
            "statistics": {"recordsMatched": 1},
        }

    monkeypatch.setattr(cloudwatch, "_execute_query", fake_exec)
    ret = cloudwatch._fetch_chunk(None, "/g", "q", start, end, on_chunk=seen.append)
    assert ret == []
    assert len(seen) == 2


@pytest.mark.parametrize(
    "entrypoint, fixture_name, extra",
    [
        ("main", "sample_cloudwatch_results", []),
        (
            "content_main",
            "sample_content_cloudwatch_results",
            ["--content-type", "rpm"],
        ),
    ],
)
def test_cli_streams_chunks_to_parquet(
    request, tmp_path, monkeypatch, entrypoint, fixture_name, extra
):
    from pulp_access_logs_exporter import cli

    records = request.getfixturevalue(fixture_name)
    output = tmp_path / "cli_out.parquet"

    def fake_fetch(*, on_chunk=None, **_kwargs):
        assert on_chunk is not None
        for rec in records:
            on_chunk([rec])
        return []

    monkeypatch.setattr(
        "sys.argv",
        [
            "prog",
            "--cloudwatch-group",
            "/g",
            "--start-time",
            "2026-06-09T14:00:00Z",
            "--end-time",
            "2026-06-09T14:59:59Z",
            "--output-path",
            str(output),
            *extra,
        ],
    )
    with patch(
        "pulp_access_logs_exporter.cloudwatch.fetch_cloudwatch_logs",
        side_effect=fake_fetch,
    ):
        assert getattr(cli, entrypoint)() == 0

    assert output.exists()
    table = pq.read_table(output)
    assert isinstance(table, pa.Table)
    assert len(table) > 0
