"""Tests for CloudWatch query truncation handling and automatic subdivision."""

import random
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from pulp_access_logs_exporter.cloudwatch import (
    CLOUDWATCH_RESULT_LIMIT,
    MAX_SUBDIVISION_DEPTH,
    CloudWatchTruncationError,
    _fetch_chunk,
    _is_truncated,
    fetch_cloudwatch_logs,
)


def _make_cloudwatch_record(index):
    """Build a single CloudWatch Logs Insights result row."""
    return [
        {"field": "@timestamp", "value": f"2026-06-01T00:00:{index:02d}.000Z"},
        {"field": "@message", "value": f"log line {index}"},
    ]


def _make_query_result(count, records_matched=None):
    """Build a get_query_results response with `count` records.

    A full page with no explicit `records_matched` implies there were more matches.
    """
    if records_matched is None and count >= CLOUDWATCH_RESULT_LIMIT:
        records_matched = count + 1
    return {
        "status": "Complete",
        "results": [_make_cloudwatch_record(idx % 60) for idx in range(count)],
        "statistics": {
            "recordsMatched": records_matched or count,
            "recordsScanned": count * 2,
        },
    }


@pytest.fixture
def mock_logs_client():
    client = MagicMock()
    client.start_query.return_value = {"queryId": "test-query-id"}
    return client


@pytest.mark.unit
class TestFetchChunkSubdivision:
    def test_no_subdivision_when_under_limit(self, mock_logs_client):
        mock_logs_client.get_query_results.return_value = _make_query_result(500)
        start = datetime(2026, 6, 1, 0, 0, 0)
        end = datetime(2026, 6, 1, 0, 5, 0)

        results = _fetch_chunk(mock_logs_client, "/log-group", "query", start, end)

        assert len(results) == 500
        assert mock_logs_client.start_query.call_count == 1

    def test_subdivides_on_truncation(self, mock_logs_client):
        truncated = _make_query_result(CLOUDWATCH_RESULT_LIMIT, records_matched=11882)
        not_truncated = _make_query_result(6000)

        mock_logs_client.get_query_results.side_effect = [
            truncated,
            not_truncated,
            not_truncated,
        ]

        start = datetime(2026, 6, 1, 0, 0, 0)
        end = datetime(2026, 6, 1, 0, 5, 0)

        results = _fetch_chunk(mock_logs_client, "/log-group", "query", start, end)

        assert len(results) == 12000
        assert mock_logs_client.start_query.call_count == 3

    def test_recursive_subdivision(self, mock_logs_client):
        truncated = _make_query_result(CLOUDWATCH_RESULT_LIMIT)
        ok_result = _make_query_result(3000)

        mock_logs_client.get_query_results.side_effect = [
            truncated,
            truncated,
            ok_result,
            ok_result,
            ok_result,
        ]

        start = datetime(2026, 6, 1, 0, 0, 0)
        end = datetime(2026, 6, 1, 0, 5, 0)

        results = _fetch_chunk(mock_logs_client, "/log-group", "query", start, end)

        assert len(results) == 3000 * 3
        assert mock_logs_client.start_query.call_count == 5

    def test_raises_at_max_depth_instead_of_dropping_records(self, mock_logs_client):
        truncated = _make_query_result(CLOUDWATCH_RESULT_LIMIT, records_matched=15000)
        mock_logs_client.get_query_results.return_value = truncated

        start = datetime(2026, 6, 1, 0, 0, 0)
        end = datetime(2026, 6, 1, 0, 5, 0)

        with pytest.raises(CloudWatchTruncationError):
            _fetch_chunk(
                mock_logs_client,
                "/log-group",
                "query",
                start,
                end,
                depth=MAX_SUBDIVISION_DEPTH,
            )

        assert mock_logs_client.start_query.call_count == 1

    def test_raises_when_one_second_window_is_truncated(self, mock_logs_client):
        mock_logs_client.get_query_results.return_value = _make_query_result(
            CLOUDWATCH_RESULT_LIMIT, records_matched=CLOUDWATCH_RESULT_LIMIT + 1
        )
        start = datetime(2026, 6, 1, 0, 0, 0)

        with pytest.raises(CloudWatchTruncationError):
            _fetch_chunk(
                mock_logs_client, "/log-group", "query", start, datetime(2026, 6, 1, 0, 0, 1)
            )

    def test_exactly_limit_matches_is_complete_not_truncated(self, mock_logs_client):
        exact = _make_query_result(
            CLOUDWATCH_RESULT_LIMIT, records_matched=CLOUDWATCH_RESULT_LIMIT
        )
        mock_logs_client.get_query_results.return_value = exact

        results = _fetch_chunk(
            mock_logs_client,
            "/log-group",
            "query",
            datetime(2026, 6, 1, 0, 0, 0),
            datetime(2026, 6, 1, 0, 0, 1),
        )

        assert len(results) == CLOUDWATCH_RESULT_LIMIT
        assert mock_logs_client.start_query.call_count == 1

    def test_detects_truncation_from_records_matched(self, mock_logs_client):
        """Fewer rows than the limit but more matched than returned is still truncated."""
        short = _make_query_result(9000, records_matched=9500)
        ok = _make_query_result(4000)
        mock_logs_client.get_query_results.side_effect = [short, ok, ok]

        results = _fetch_chunk(
            mock_logs_client,
            "/log-group",
            "query",
            datetime(2026, 6, 1, 0, 0, 0),
            datetime(2026, 6, 1, 0, 5, 0),
        )

        assert len(results) == 8000
        assert mock_logs_client.start_query.call_count == 3

    def test_halves_do_not_share_a_second(self, mock_logs_client):
        truncated = _make_query_result(CLOUDWATCH_RESULT_LIMIT)
        ok_result = _make_query_result(5000)

        mock_logs_client.get_query_results.side_effect = [
            truncated,
            ok_result,
            ok_result,
        ]

        start = datetime(2026, 6, 1, 0, 0, 0)
        end = datetime(2026, 6, 1, 0, 10, 0)

        _fetch_chunk(mock_logs_client, "/log-group", "query", start, end)

        calls = mock_logs_client.start_query.call_args_list
        # CloudWatch endTime is inclusive: the window [start, end) is queried as [start, end - 1]
        assert calls[0][1]["startTime"] == int(start.timestamp())
        assert calls[0][1]["endTime"] == int(end.timestamp()) - 1
        midpoint = int((start + (end - start) / 2).timestamp())
        assert calls[1][1]["startTime"] == int(start.timestamp())
        assert calls[1][1]["endTime"] == midpoint - 1
        assert calls[2][1]["startTime"] == midpoint
        assert calls[2][1]["endTime"] == int(end.timestamp()) - 1


@pytest.mark.unit
class TestFetchCloudwatchLogsIntegration:
    @patch("pulp_access_logs_exporter.cloudwatch.boto3")
    def test_multiple_chunks_with_subdivision(self, mock_boto3):
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.start_query.return_value = {"queryId": "q1"}

        truncated = _make_query_result(CLOUDWATCH_RESULT_LIMIT)
        ok_small = _make_query_result(100)

        mock_client.get_query_results.side_effect = [
            ok_small,
            truncated,
            ok_small,
            ok_small,
        ]

        start = datetime(2026, 6, 1, 0, 0, 0)
        end = datetime(2026, 6, 1, 0, 10, 0)

        results = fetch_cloudwatch_logs(
            log_group="/log-group",
            query="fields @timestamp",
            start_time=int(start.timestamp()),
            end_time=int(end.timestamp()) - 1,  # inclusive end
        )

        assert len(results) == 100 + 100 + 100
        assert mock_client.start_query.call_count == 4


class FakeInsights:
    """Minimal in-memory CloudWatch Logs Insights.

    Events are whole-second epochs. Like the real service, both ``startTime`` and
    ``endTime`` are inclusive and results are cut at ``limit`` (newest first) while
    ``recordsMatched`` reports the true match count.
    """

    def __init__(self, event_seconds):
        self.events = sorted(event_seconds)
        self.queries = []
        self._pending = {}

    def start_query(self, logGroupNames, startTime, endTime, queryString, limit):
        self.queries.append((startTime, endTime))
        matched = [e for e in self.events if startTime <= e <= endTime]
        rows = [
            [{"field": "@timestamp", "value": str(e)}, {"field": "@message", "value": f"event-{e}-{i}"}]
            for i, e in enumerate(reversed(matched[-limit:]))
        ]
        query_id = f"q{len(self.queries)}"
        self._pending[query_id] = {
            "status": "Complete",
            "results": rows,
            "statistics": {"recordsMatched": float(len(matched))},
        }
        return {"queryId": query_id}

    def get_query_results(self, queryId):
        return self._pending[queryId]


@pytest.mark.unit
class TestEveryEventReturnedExactlyOnce:
    """Windows must partition the range: no duplicates at boundaries, no loss."""

    BASE = int(datetime(2026, 6, 1, 0, 0, 0).timestamp())

    def _export(self, fake, first, last):
        with patch("pulp_access_logs_exporter.cloudwatch.boto3") as mock_boto3:
            mock_boto3.client.return_value = fake
            return fetch_cloudwatch_logs(
                log_group="/log-group",
                query="fields @timestamp",
                start_time=first,
                end_time=last,
            )

    @staticmethod
    def _messages(results):
        return sorted(r["@message"] for r in results)

    def test_dense_traffic_has_no_boundary_duplicates(self):
        # ~30 events in every second of the hour, like a busy content app
        events = [self.BASE + sec for sec in range(3600) for _ in range(3)]
        fake = FakeInsights(events)

        results = self._export(fake, self.BASE, self.BASE + 3599)

        assert len(results) == len(events)
        assert len({r["@message"] for r in results}) == len(events)

    def test_bursts_that_force_bisection_are_exact(self):
        rng = random.Random(7)
        events = [self.BASE + rng.randrange(3600) for _ in range(5000)]
        # one burst well over the 10K limit inside a few seconds
        events += [self.BASE + 1234 + rng.randrange(3) for _ in range(12000)]
        fake = FakeInsights(events)

        results = self._export(fake, self.BASE, self.BASE + 3599)

        assert len(results) == len(events)
        timestamps = sorted(int(r["@timestamp"]) for r in results)
        assert timestamps == sorted(events)

    def test_windows_partition_the_inclusive_range(self):
        events = [self.BASE + sec for sec in range(0, 3600, 7)]
        fake = FakeInsights(events)

        self._export(fake, self.BASE, self.BASE + 3599)

        starts_ends = sorted(fake.queries)
        assert starts_ends[0][0] == self.BASE
        assert starts_ends[-1][1] == self.BASE + 3599
        for (_, end), (next_start, _) in zip(starts_ends, starts_ends[1:]):
            assert next_start == end + 1

    @pytest.mark.parametrize("tz", ["America/New_York", "Europe/London"])
    def test_independent_of_container_timezone_across_dst(self, monkeypatch, tz):
        import time

        monkeypatch.setenv("TZ", tz)
        time.tzset()
        try:
            # 2026-03-08 06:30Z..07:30Z spans the US spring-forward instant
            base = int(datetime(2026, 3, 8, 6, 30, tzinfo=timezone.utc).timestamp())
            events = [base + sec for sec in range(3600) for _ in range(2)]
            fake = FakeInsights(events)

            results = self._export(fake, base, base + 3599)

            assert len(results) == len(events)
            starts_ends = sorted(fake.queries)
            assert starts_ends[0][0] == base
            assert starts_ends[-1][1] == base + 3599
            for (_, end), (next_start, _) in zip(starts_ends, starts_ends[1:]):
                assert next_start == end + 1
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_burst_beyond_resolution_fails_loudly(self):
        # 20K events inside a single second cannot be split any further
        events = [self.BASE + 10] * 20000
        fake = FakeInsights(events)

        with pytest.raises(CloudWatchTruncationError):
            self._export(fake, self.BASE, self.BASE + 299)


@pytest.mark.unit
class TestTruncationEdgeCases:
    def test_two_second_window_is_split_into_one_second_queries(self, mock_logs_client):
        """A truncated 2s window must be split even when it sits at a deep level."""
        truncated = _make_query_result(CLOUDWATCH_RESULT_LIMIT, records_matched=15000)
        ok = _make_query_result(7500)
        mock_logs_client.get_query_results.side_effect = [truncated, ok, ok]

        results = _fetch_chunk(
            mock_logs_client,
            "/log-group",
            "query",
            datetime(2026, 6, 1, 0, 0, 0),
            datetime(2026, 6, 1, 0, 0, 2),
            depth=MAX_SUBDIVISION_DEPTH - 1,
        )

        assert len(results) == 15000
        assert mock_logs_client.start_query.call_count == 3

    def test_depth_bound_is_not_reached_by_a_five_minute_chunk(self):
        # 300 -> 150 -> 75 -> 38 -> 19 -> 10 -> 5 -> 3 -> 2 -> 1: one-second windows come first
        # the larger half is the worst path: _fetch_chunk bisects at start + width // 2
        width, depth = 300, 0
        while width >= 2:
            width -= width // 2
            depth += 1
        assert depth < MAX_SUBDIVISION_DEPTH

    def test_aggregating_queries_only_truncate_on_a_full_page(self):
        few_rows = _make_query_result(5, records_matched=250000)
        assert _is_truncated(few_rows, "fields @message | stats count(*) by bin(1m)") is False
        assert _is_truncated(few_rows, "fields @message | STATS count(*)") is False
        assert _is_truncated(few_rows, "fields @message | filter x") is True
        full = _make_query_result(CLOUDWATCH_RESULT_LIMIT, records_matched=CLOUDWATCH_RESULT_LIMIT)
        assert _is_truncated(full, "stats count(*) by x") is True

    def test_missing_records_matched_falls_back_to_full_page(self):
        result = {"status": "Complete", "results": [[]] * CLOUDWATCH_RESULT_LIMIT}
        assert _is_truncated(result, "fields @message") is True
        assert _is_truncated({"status": "Complete", "results": [[]] * 3}, "fields @message") is False


@pytest.mark.unit
class TestProductionQueriesAreEventLevel:
    """recordsMatched is only trusted for queries that return one row per event."""

    def test_real_queries_are_not_treated_as_aggregating(self):
        from pulp_access_logs_exporter.cloudwatch import _AGGREGATING_QUERY_RE, build_query
        from pulp_access_logs_exporter.content_cloudwatch import build_content_query

        queries = [build_query("/api/pypi/", "/livez,/status")]
        queries += [build_content_query(t) for t in ("rpm", "python", "maven")]
        for query in queries:
            assert _AGGREGATING_QUERY_RE.search(query) is None, query


@pytest.mark.unit
class TestCliPropagatesTruncationErrors:
    @pytest.mark.parametrize(
        "entrypoint, extra",
        [("main", []), ("content_main", ["--content-type", "rpm"])],
    )
    def test_unresolvable_window_fails_without_writing_output(
        self, tmp_path, monkeypatch, entrypoint, extra
    ):
        from pulp_access_logs_exporter import cli

        output = tmp_path / "out.parquet"
        argv = [
            "prog",
            "--cloudwatch-group", "/log-group",
            "--start-time", "2026-06-01T00:00:00Z",
            "--end-time", "2026-06-01T00:59:59Z",
            "--output-path", str(output),
            *extra,
        ]
        monkeypatch.setattr("sys.argv", argv)
        with patch(
            "pulp_access_logs_exporter.cloudwatch.fetch_cloudwatch_logs",
            side_effect=CloudWatchTruncationError("window too dense"),
        ):
            with pytest.raises(CloudWatchTruncationError):
                getattr(cli, entrypoint)()

        assert not output.exists()
