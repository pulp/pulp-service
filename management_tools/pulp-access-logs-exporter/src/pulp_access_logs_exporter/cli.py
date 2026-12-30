"""CLI interface for access logs exporter."""

import argparse
import sys
import re
from datetime import UTC, datetime, timedelta, timezone

from pulp_access_logs_exporter.content_parser import CONTENT_TYPE_EXTENSIONS


def parse_args(args=None):
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Export Pulp access logs from CloudWatch to Parquet format"
    )

    parser.add_argument(
        "--cloudwatch-group",
        required=True,
        help="CloudWatch log group name (e.g., /aws/containerinsights/cluster/application)",
    )

    parser.add_argument(
        "--start-time",
        required=True,
        help='Start timestamp - ISO format (2026-02-04T14:00:00Z) or relative ("1 hour ago")',
    )

    parser.add_argument(
        "--end-time",
        required=True,
        help='End timestamp - ISO format or relative ("now", "15 minutes ago")',
    )

    parser.add_argument(
        "--output-path",
        required=True,
        help="Local file path or S3 URI (s3://bucket/key)",
    )

    parser.add_argument(
        "--aws-region",
        default="us-east-1",
        help="AWS region (default: us-east-1)",
    )

    parser.add_argument(
        "--filter-paths",
        default="/api/pypi/",
        help="Include only these path prefixes (default: /api/pypi/)",
    )

    parser.add_argument(
        "--exclude-paths",
        default="/livez,/status",
        help="Exclude these paths (default: /livez,/status)",
    )

    parser.add_argument(
        "--s3-access-key-id",
        help="AWS access key ID for S3 (if different from CloudWatch credentials)",
    )

    parser.add_argument(
        "--s3-secret-access-key",
        help="AWS secret access key for S3 (if different from CloudWatch credentials)",
    )

    parser.add_argument(
        "--s3-session-token",
        help="AWS session token for S3 (if using temporary credentials)",
    )

    parser.add_argument(
        "--s3-endpoint-url",
        help="Custom S3 endpoint URL (e.g. for MinIO: http://minio-host:9000)",
    )

    parser.add_argument(
        "--s3-region",
        help="AWS region for S3 (if different from --aws-region)",
    )

    return parser.parse_args(args)


def parse_time(time_str: str) -> datetime:
    """
    Parse time from ISO format or relative string.

    Args:
        time_str: ISO timestamp or relative time ("1 hour ago", "now", etc.)

    Returns:
        datetime object
    """
    # Handle "now"
    if time_str.lower() == "now":
        return datetime.now(timezone.utc)

    # Handle relative times like "1 hour ago", "15 minutes ago"
    relative_match = re.match(r'(\d+)\s+(minute|hour|day)s?\s+ago', time_str.lower())
    if relative_match:
        value = int(relative_match.group(1))
        unit = relative_match.group(2)

        if unit == 'minute':
            delta = timedelta(minutes=value)
        elif unit == 'hour':
            delta = timedelta(hours=value)
        elif unit == 'day':
            delta = timedelta(days=value)

        return datetime.now(timezone.utc) - delta

    # Try to parse as ISO format
    try:
        # Handle both with and without 'Z' suffix
        if time_str.endswith('Z'):
            dt = datetime.fromisoformat(time_str.replace('Z', '+00:00'))
        else:
            dt = datetime.fromisoformat(time_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except ValueError:
        raise ValueError(f"Invalid time format: {time_str}")


def _extract_s3_credentials(args):
    if not (args.s3_access_key_id and args.s3_secret_access_key):
        return None
    s3_credentials = {
        'access_key': args.s3_access_key_id,
        'secret_key': args.s3_secret_access_key,
    }
    if args.s3_session_token:
        s3_credentials['session_token'] = args.s3_session_token
    if args.s3_endpoint_url:
        s3_credentials['endpoint_url'] = args.s3_endpoint_url
    if args.s3_region:
        s3_credentials['region'] = args.s3_region
    return s3_credentials


def main():
    """Main entry point for CLI."""
    import time as time_module
    from pulp_access_logs_exporter.cloudwatch import (
        build_query,
        fetch_cloudwatch_logs,
        convert_to_arrow_table,
    )
    from pulp_access_logs_exporter.writer import SCHEMA, StreamingParquetWriter

    start_time = time_module.time()
    args = parse_args()

    print("=" * 60)
    print("Pulp Access Logs Exporter")
    print("=" * 60)

    # 1. Parse start/end times
    print("\nParsing time range...")
    start_dt = parse_time(args.start_time)
    end_dt = parse_time(args.end_time)

    print(f"  Start: {start_dt.isoformat()}")
    print(f"  End:   {end_dt.isoformat()}")
    print(f"  Duration: {end_dt - start_dt}")

    # 2. Build CloudWatch Logs Insights query
    print("\nBuilding CloudWatch Logs Insights query...")
    query = build_query(args.filter_paths, args.exclude_paths)
    print(f"  Filter paths: {args.filter_paths}")
    print(f"  Exclude paths: {args.exclude_paths}")

    # 3. Fetch logs from CloudWatch and stream row groups to Parquet
    print("\nQuerying CloudWatch Logs...")
    print(f"  Log group: {args.cloudwatch_group}")
    print(f"  Region: {args.aws_region}")
    print(f"  Output: {args.output_path}")
    print(f"  Schema: {SCHEMA}")

    s3_credentials = _extract_s3_credentials(args)

    with StreamingParquetWriter(
        args.output_path, SCHEMA, s3_credentials=s3_credentials
    ) as writer:
        results = fetch_cloudwatch_logs(
            log_group=args.cloudwatch_group,
            query=query,
            start_time=int(start_dt.timestamp()),
            end_time=int(end_dt.timestamp()),
            region=args.aws_region,
            on_chunk=lambda chunk: writer.write_table(convert_to_arrow_table(chunk)),
        )
        # Support tests/callers that patch fetch_cloudwatch_logs to return a list directly.
        if results and writer.rows_written == 0:
            writer.write_table(convert_to_arrow_table(results))

    if writer.rows_written == 0:
        print("\nNo logs found in the specified time range.")
        return 0

    # 4. Print statistics
    elapsed = time_module.time() - start_time
    print("\n" + "=" * 60)
    print("Export completed successfully!")
    print("=" * 60)
    print(f"  Records exported: {writer.rows_written}")
    print(f"  Time elapsed: {elapsed:.2f} seconds")
    print("=" * 60)

    return 0


def parse_content_args(args=None):
    """Parse command-line arguments for content logs exporter."""
    parser = argparse.ArgumentParser(
        description="Export Pulp content download logs from CloudWatch to Parquet format"
    )

    parser.add_argument("--cloudwatch-group", required=True, help="CloudWatch log group name")
    parser.add_argument("--start-time", required=True, help='Start timestamp - ISO format or relative ("1 hour ago")')
    parser.add_argument("--end-time", required=True, help='End timestamp - ISO format or relative ("now")')
    parser.add_argument("--output-path", required=True, help="Local file path or S3 URI (s3://bucket/key)")
    parser.add_argument("--content-type", required=True, choices=sorted(CONTENT_TYPE_EXTENSIONS), help="Content type to export")
    parser.add_argument("--aws-region", default="us-east-1", help="AWS region (default: us-east-1)")
    parser.add_argument("--s3-access-key-id", help="AWS access key ID for S3")
    parser.add_argument("--s3-secret-access-key", help="AWS secret access key for S3")
    parser.add_argument("--s3-session-token", help="AWS session token for S3")
    parser.add_argument("--s3-endpoint-url", help="Custom S3 endpoint URL")
    parser.add_argument("--s3-region", help="AWS region for S3 (if different from --aws-region)")

    return parser.parse_args(args)


def content_main():
    """Main entry point for content logs exporter CLI."""
    import time as time_module
    from pulp_access_logs_exporter.cloudwatch import fetch_cloudwatch_logs
    from pulp_access_logs_exporter.content_cloudwatch import (
        build_content_query,
        convert_content_to_arrow_table,
    )
    from pulp_access_logs_exporter.content_schemas import SCHEMAS
    from pulp_access_logs_exporter.writer import StreamingParquetWriter

    start_time = time_module.time()
    args = parse_content_args()

    print("=" * 60)
    print(f"Pulp Content Logs Exporter ({args.content_type})")
    print("=" * 60)

    print("\nParsing time range...")
    start_dt = parse_time(args.start_time)
    end_dt = parse_time(args.end_time)

    print(f"  Start: {start_dt.isoformat()}")
    print(f"  End:   {end_dt.isoformat()}")
    print(f"  Duration: {end_dt - start_dt}")

    print("\nBuilding CloudWatch Logs Insights query...")
    query = build_content_query(args.content_type)

    schema = SCHEMAS[args.content_type]
    print("\nQuerying CloudWatch Logs...")
    print(f"  Log group: {args.cloudwatch_group}")
    print(f"  Region: {args.aws_region}")
    print(f"  Content type: {args.content_type}")
    print(f"  Output: {args.output_path}")
    print(f"  Schema: {schema}")

    s3_credentials = _extract_s3_credentials(args)

    with StreamingParquetWriter(
        args.output_path, schema, s3_credentials=s3_credentials
    ) as writer:
        results = fetch_cloudwatch_logs(
            log_group=args.cloudwatch_group,
            query=query,
            start_time=int(start_dt.timestamp()),
            end_time=int(end_dt.timestamp()),
            region=args.aws_region,
            on_chunk=lambda chunk: writer.write_table(
                convert_content_to_arrow_table(chunk, args.content_type)
            ),
        )
        if results and writer.rows_written == 0:
            writer.write_table(
                convert_content_to_arrow_table(results, args.content_type)
            )

    if writer.rows_written == 0:
        print(f"\nNo {args.content_type} downloads found in the logs.")
        return 0

    elapsed = time_module.time() - start_time
    print("\n" + "=" * 60)
    print("Export completed successfully!")
    print("=" * 60)
    print(f"  Records exported: {writer.rows_written}")
    print(f"  Time elapsed: {elapsed:.2f} seconds")
    print("=" * 60)

    return 0


def parse_upload_args(args=None):
    """Parse command-line arguments for upload command."""
    parser = argparse.ArgumentParser(
        description="Upload a local Parquet file to S3"
    )

    parser.add_argument(
        "--source",
        required=True,
        help="Local file path to upload",
    )

    parser.add_argument(
        "--destination",
        required=True,
        help="S3 URI (s3://bucket/key)",
    )

    parser.add_argument(
        "--s3-access-key-id",
        help="AWS access key ID for S3",
    )

    parser.add_argument(
        "--s3-secret-access-key",
        help="AWS secret access key for S3",
    )

    parser.add_argument(
        "--s3-session-token",
        help="AWS session token for S3 (if using temporary credentials)",
    )

    parser.add_argument(
        "--s3-endpoint-url",
        help="Custom S3 endpoint URL (e.g. for MinIO: http://minio-host:9000)",
    )

    parser.add_argument(
        "--s3-region",
        help="AWS region for the S3 bucket",
    )

    return parser.parse_args(args)


def upload_main():
    """Main entry point for upload CLI."""
    from pulp_access_logs_exporter.writer import upload_file

    args = parse_upload_args()

    s3_credentials = None
    if args.s3_access_key_id and args.s3_secret_access_key:
        s3_credentials = {
            'access_key': args.s3_access_key_id,
            'secret_key': args.s3_secret_access_key,
        }
        if args.s3_session_token:
            s3_credentials['session_token'] = args.s3_session_token
        if args.s3_endpoint_url:
            s3_credentials['endpoint_url'] = args.s3_endpoint_url
        if args.s3_region:
            s3_credentials['region'] = args.s3_region

    upload_file(args.source, args.destination, s3_credentials=s3_credentials)
    return 0


if __name__ == "__main__":
    sys.exit(main())
