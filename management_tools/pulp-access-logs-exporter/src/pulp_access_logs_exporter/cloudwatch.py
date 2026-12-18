"""CloudWatch Logs Insights query execution."""

import re
import time
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Callable, Optional
import boto3
import pyarrow as pa
from pulp_access_logs_exporter.writer import SCHEMA


def build_query(
    filter_paths: str = "/api/pypi/", exclude_paths: str = "/livez,/status"
) -> str:
    """
    Build CloudWatch Logs Insights query with parsing and filtering.

    All parsing and filtering is done server-side in CloudWatch Logs Insights.
    Returns structured results ready for conversion to PyArrow Table.

    Args:
        filter_paths: Include only these path prefixes (default: /api/pypi/)
        exclude_paths: Exclude these paths (default: /livez,/status)

    Returns:
        CloudWatch Logs Insights query string
    """
    # Build filter for include paths (currently only supports single path)
    # Escape forward slashes for CloudWatch Logs Insights regex
    filter_pattern = filter_paths.replace("/", "\\/")

    # Build exclude filters
    exclude_filters = []
    if exclude_paths:
        for path in exclude_paths.split(","):
            path = path.strip()
            if path:
                # Escape forward slashes
                escaped_path = path.replace("/", "\\/")
                exclude_filters.append(f"| filter @message not like /{escaped_path}/")

    # Always exclude django warnings
    exclude_filters.append("| filter @message not like /django.request:WARNING/")

    # Build complete query
    query_parts = [
        "fields @timestamp, @message",
        f"| filter @message like /{filter_pattern}/",
    ]
    query_parts.extend(exclude_filters)
    query_parts.extend(
        [
            '| parse @message "user:* org_id" as parsed_user',
            '| parse @message "org_id:* " as parsed_org_id',
            "| parse @message '/api/pypi/*/*/simple/' as parsed_domain, parsed_distribution",
            "| parse @message '/simple/*/ ' as parsed_package",
            "| filter ispresent(parsed_package)",
            "| parse message ' HTTP/1.1\" * ' as parsed_status_code",
            '| parse message \'"-" "*" \' as parsed_user_agent',
            "| parse message ' x_forwarded_for:\"*\"' as xff",
            "| parse xff '*,*' as client_ip, xff_rest",
            "| fields @timestamp, @message, parsed_user as user, parsed_org_id as org_id, parsed_domain as domain, parsed_distribution as distribution, parsed_package as package, parsed_status_code as status_code, parsed_user_agent as user_agent, coalesce(client_ip, xff) as x_forwarded_for",
        ]
    )

    return "\n    ".join(query_parts)


CLOUDWATCH_RESULT_LIMIT = 10000
# A 300s chunk reaches one-second windows at depth 9 (300 -> 150 -> 75 -> 38 -> 19 -> 10 -> 5
# -> 3 -> 2 -> 1). A window is only split when it is truncated and wider than one second, so
# this is a safety bound that is not reached in practice; the one-second limit comes first.
MAX_SUBDIVISION_DEPTH = 10


class CloudWatchTruncationError(RuntimeError):
    """Raised when a query window still hits the result limit and cannot be split.

    Exporting anyway would silently drop records, so the export fails instead.
    """


def _execute_query(
    logs_client, log_group: str, query: str, start_epoch: int, end_epoch: int
) -> dict:
    """Start a CloudWatch Logs Insights query and poll until complete.

    ``start_epoch`` and ``end_epoch`` are passed to ``start_query`` unchanged.
    CloudWatch treats both as inclusive whole seconds.
    """
    response = logs_client.start_query(
        logGroupNames=[log_group],
        startTime=start_epoch,
        endTime=end_epoch,
        queryString=query,
        limit=CLOUDWATCH_RESULT_LIMIT,
    )

    query_id = response["queryId"]
    max_wait_seconds = 300
    poll_interval = 2
    max_poll_interval = 30
    start_poll_time = time.time()

    while True:
        if time.time() - start_poll_time > max_wait_seconds:
            raise TimeoutError(
                f"Timed out after {max_wait_seconds} seconds waiting for query {query_id} to complete"
            )

        result = logs_client.get_query_results(queryId=query_id)
        status = result["status"]

        if status == "Complete":
            return result
        elif status in ["Failed", "Cancelled"]:
            raise RuntimeError(f"Query {query_id} failed with status: {status}")

        time.sleep(poll_interval)
        poll_interval = min(poll_interval * 2, max_poll_interval)


_AGGREGATING_QUERY_RE = re.compile(r"(?:^|\|)\s*stats\b", re.IGNORECASE | re.MULTILINE)


def _is_truncated(result: dict, query: str = "") -> bool:
    """True when the query matched more events than it returned.

    ``statistics.recordsMatched`` is the true number of matching events, so it
    tells a window that happens to hold exactly CLOUDWATCH_RESULT_LIMIT events
    (complete) from one that held more (truncated). It equals ``len(results)`` for
    every non-truncated window of a query that returns one row per event (plain
    ``filter``/``parse``/``fields`` pipelines). A ``stats`` stage aggregates many
    events into fewer rows, so for those queries, and when ``recordsMatched`` is
    missing, only a full page counts as truncation.
    """
    returned = len(result["results"])
    matched = result.get("statistics", {}).get("recordsMatched")
    if matched is None or _AGGREGATING_QUERY_RE.search(query):
        return returned >= CLOUDWATCH_RESULT_LIMIT
    return int(matched) > returned


def _fetch_chunk(
    logs_client,
    log_group: str,
    query: str,
    chunk_start: datetime,
    chunk_end: datetime,
    depth: int = 0,
    on_chunk: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> List[Dict[str, Any]]:
    """
    Fetch the half-open window [chunk_start, chunk_end), subdividing on truncation.

    ``start_query`` treats ``endTime`` as inclusive, so the window is queried as
    ``[start, end - 1]`` in whole seconds. Adjacent windows therefore never share
    a second and no event is returned twice.

    When a window returns CLOUDWATCH_RESULT_LIMIT records, or matches more
    events than it returned, it is truncated. The window is bisected on a whole
    second and each half is queried separately. If a window is still truncated
    at MAX_SUBDIVISION_DEPTH, or cannot be split any further,
    CloudWatchTruncationError is raised rather than dropping records.
    """
    start_epoch = int(chunk_start.timestamp())
    end_epoch = int(chunk_end.timestamp())
    print(
        f"{'  ' * depth}Querying logs from {chunk_start.isoformat()} to {chunk_end.isoformat()} (end exclusive)..."
    )

    result = _execute_query(
        logs_client,
        log_group,
        query,
        start_epoch,
        end_epoch - 1,
    )

    chunk_results = result["results"]
    print(f"{'  ' * depth}  Retrieved {len(chunk_results)} records")

    if _is_truncated(result, query):
        returned_count = len(chunk_results)
        records_matched = result.get("statistics", {}).get("recordsMatched", 0)
        del result, chunk_results
        if depth >= MAX_SUBDIVISION_DEPTH or end_epoch - start_epoch < 2:
            raise CloudWatchTruncationError(
                f"Window {chunk_start.isoformat()} to {chunk_end.isoformat()} is still "
                f"truncated at depth {depth} (returned {returned_count}, "
                f"matched {records_matched}); refusing to export incomplete data."
            )
        midpoint_epoch = start_epoch + (end_epoch - start_epoch) // 2
        midpoint = datetime.fromtimestamp(midpoint_epoch, tz=timezone.utc)
        print(
            f"{'  ' * depth}  Truncated at {returned_count} records "
            f"(matched {records_matched}), subdividing at {midpoint.isoformat()}..."
        )
        first_half = _fetch_chunk(
            logs_client, log_group, query, chunk_start, midpoint, depth + 1, on_chunk=on_chunk
        )
        second_half = _fetch_chunk(
            logs_client, log_group, query, midpoint, chunk_end, depth + 1, on_chunk=on_chunk
        )
        return first_half + second_half

    records = [{item["field"]: item["value"] for item in record} for record in chunk_results]
    if on_chunk is not None:
        if records:
            on_chunk(records)
        return []
    return records


def fetch_cloudwatch_logs(
    log_group: str,
    query: str,
    start_time: int,
    end_time: int,
    region: str = "us-east-1",
    on_chunk: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
) -> List[Dict[str, Any]]:
    """
    Execute CloudWatch Logs Insights query and poll for results.

    Uses boto3 logs.start_query() to start async query, then polls with
    logs.get_query_results() until Complete. Handles time-based chunking
    for queries that may return >10K results.

    ``start_time`` and ``end_time`` are both inclusive epoch seconds (matching
    CloudWatch), so ``end_time`` may be e.g. ``HH:59:59``. The range is split into
    5-minute windows that never overlap. A window that hits the 10K limit is
    bisected until no truncation occurs (up to MAX_SUBDIVISION_DEPTH levels);
    if it cannot be resolved, CloudWatchTruncationError is raised.

    Args:
        log_group: CloudWatch log group name
        query: CloudWatch Logs Insights query string
        start_time: Start timestamp (Unix epoch seconds), inclusive
        end_time: End timestamp (Unix epoch seconds), inclusive
        region: AWS region
        on_chunk: Optional callback invoked with each 5-minute chunk's records.
            When provided, records are streamed to the callback rather than
            accumulated in memory, and an empty list is returned.

    Returns:
        List of structured records (already parsed by Logs Insights), or [] when
        ``on_chunk`` is provided.
    """
    logs_client = boto3.client("logs", region_name=region)

    chunk_duration = timedelta(minutes=5)
    # UTC keeps the 5-minute stepping independent of the container's timezone/DST.
    start_dt = datetime.fromtimestamp(start_time, tz=timezone.utc)
    # Internally windows are half-open, so move the inclusive end up one second.
    end_dt = datetime.fromtimestamp(end_time + 1, tz=timezone.utc)

    all_results = []
    total_records = 0
    current = start_dt

    def _emit(chunk):
        nonlocal total_records
        if chunk:
            total_records += len(chunk)
            on_chunk(chunk)

    emit_cb = _emit if on_chunk is not None else None

    while current < end_dt:
        chunk_end = min(current + chunk_duration, end_dt)
        chunk_records = _fetch_chunk(
            logs_client, log_group, query, current, chunk_end, on_chunk=emit_cb
        )
        if emit_cb is not None:
            if chunk_records:
                emit_cb(chunk_records)
        else:
            total_records += len(chunk_records)
            all_results.extend(chunk_records)
        current = chunk_end

    print(f"Total records retrieved: {total_records}")
    return all_results


def convert_to_arrow_table(results: List[Dict[str, Any]]) -> pa.Table:
    """
    Convert CloudWatch Logs Insights results to PyArrow Table.

    Results are already parsed by CloudWatch query. Convert to PyArrow Table
    with proper schema. No pandas needed - pyarrow handles everything.

    Args:
        results: List of records from CloudWatch Logs Insights

    Returns:
        pyarrow.Table ready for Parquet export
    """
    if not results:
        # Return empty table with schema
        return pa.table({field.name: [] for field in SCHEMA}, schema=SCHEMA)

    # Convert CloudWatch results to records matching our schema
    records = []
    for result in results:
        # Convert "-" to None for proper null handling
        user = result.get("user")
        if user == "-":
            user = None

        org_id = result.get("org_id")
        if org_id == "-":
            org_id = None

        # Parse timestamp from ISO format as timezone-naive UTC
        # PyArrow schema uses pa.timestamp('ns') which is timezone-naive
        timestamp_str = result.get("@timestamp", "")
        timestamp = datetime.fromisoformat(
            timestamp_str.replace("Z", "+00:00")
        ).replace(tzinfo=None)

        # Convert status_code to int
        status_code = int(result.get("status_code", 0))

        record = {
            "timestamp": timestamp,
            "message": result.get("@message", ""),
            "user": user,
            "org_id": org_id,
            "domain": result.get("domain", ""),
            "distribution": result.get("distribution", ""),
            "package": result.get("package", ""),
            "status_code": status_code,
            "user_agent": result.get("user_agent", ""),
            "x_forwarded_for": result.get("x_forwarded_for", ""),
        }
        records.append(record)

    # Create PyArrow Table with schema
    table = pa.Table.from_pylist(records, schema=SCHEMA)
    return table
