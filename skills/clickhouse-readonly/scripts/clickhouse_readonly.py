#!/usr/bin/env python3
"""Execute a bounded, read-only ClickHouse query over its HTTP interface."""

from __future__ import annotations

import argparse
import base64
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from credentials import load_credentials


MAX_ROWS = 1_000
ENVIRONMENTS = ("dev", "staging", "prod")
DEFAULT_DATABASE = "default"
FORBIDDEN = re.compile(r"\b(?:ALTER|ATTACH|CREATE|DELETE|DETACH|DROP|FORMAT|GRANT|INSERT|INTO|KILL|OPTIMIZE|RENAME|REVOKE|SET|SYSTEM|TRUNCATE|UPDATE|USE)\b", re.IGNORECASE)
READ_QUERY = re.compile(r"^(?:SELECT\b|WITH\b[\s\S]*\bSELECT\b)", re.IGNORECASE)
LIMIT = re.compile(r"\bLIMIT\s+(\d+)\b", re.IGNORECASE)
USER_AGENT = "clickhouse-readonly/1.0"
EXPLAIN_PREFIXES = {
    "plan": "EXPLAIN indexes = 1",
    "estimate": "EXPLAIN ESTIMATE",
    "pipeline": "EXPLAIN PIPELINE",
}
QUERY_LOG_SORTS = {
    "total_time": "total_ms",
    "p95_time": "p95_ms",
    "read_bytes": "read_bytes_total",
    "memory": "max_memory_bytes",
    "executions": "executions",
}
MAX_QUERY_LOG_HOURS = 168
MAX_QUERY_LOG_TOP = 100
CLOUD_CLUSTER = "default"


def validate(query: str, *, generated_catalog_query: bool = False) -> str:
    query = query.strip()
    if not query:
        raise ValueError("Query is empty")
    if ";" in query or "--" in query or "/*" in query or "*/" in query:
        raise ValueError("Comments and multi-statement queries are not allowed")
    if not READ_QUERY.match(query):
        raise ValueError("Only SELECT or WITH … SELECT queries are allowed")
    if FORBIDDEN.search(query) and not generated_catalog_query:
        raise ValueError("Query contains a forbidden keyword")
    limits = LIMIT.findall(query)
    if not limits:
        raise ValueError(f"Query must include a literal LIMIT no greater than {MAX_ROWS}")
    if any(int(limit) > MAX_ROWS for limit in limits):
        raise ValueError(f"LIMIT must not exceed {MAX_ROWS}")
    return query


def endpoint(url: str, database: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("ClickHouse url in the credentials file must be an http(s) URL")
    parameters = dict(parse_qsl(parts.query, keep_blank_values=True))
    parameters.update({
        "database": database,
        "readonly": "1",
        "max_execution_time": "30",
        "max_result_rows": str(MAX_ROWS),
        "result_overflow_mode": "break",
    })
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(parameters), ""))


def execute(url: str, user: str, password: str, database: str, query: str, timeout: float) -> str:
    credentials = base64.b64encode(f"{user}:{password}".encode()).decode()
    request = Request(
        endpoint(url, database),
        data=(query + " FORMAT JSONEachRow").encode(),
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "text/plain; charset=utf-8",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8")
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ClickHouse returned HTTP {error.code}: {body}") from error
    except URLError as error:
        raise RuntimeError(f"Could not reach ClickHouse: {error.reason}") from error


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def catalog_query(args: argparse.Namespace, database: str) -> str:
    if args.list_databases:
        return f"SELECT name FROM system.databases ORDER BY name LIMIT {MAX_ROWS}"
    if args.list_tables:
        return (
            "SELECT name, engine, comment FROM system.tables "
            f"WHERE database = {sql_literal(database)} ORDER BY name LIMIT {MAX_ROWS}"
        )
    if args.schema:
        if not args.table:
            raise ValueError("--table is required with --schema")
        return (
            "SELECT create_table_query FROM system.tables "
            f"WHERE database = {sql_literal(database)} AND name = {sql_literal(args.table)} LIMIT 1"
        )
    raise ValueError("No query source selected")


def system_table(name: str, all_replicas: bool) -> str:
    return f"clusterAllReplicas({sql_literal(CLOUD_CLUSTER)}, system.{name})" if all_replicas else f"system.{name}"


def table_filter(database: str, table: str) -> str:
    return f"database = {sql_literal(database)} AND table = {sql_literal(table)}"


def require_table(args: argparse.Namespace, mode: str) -> str:
    if not args.table:
        raise ValueError(f"--table is required with {mode}")
    return args.table


def table_stats_query(database: str, table: str) -> str:
    return (
        "SELECT engine, partition_key, sorting_key, primary_key, sampling_key, total_rows, total_bytes, "
        "total_bytes_uncompressed, parts, active_parts, metadata_modification_time "
        f"FROM system.tables WHERE database = {sql_literal(database)} AND name = {sql_literal(table)} LIMIT 1"
    )


def partition_stats_query(database: str, table: str) -> str:
    return (
        "SELECT partition, count() AS parts, sum(rows) AS rows, "
        "sum(data_compressed_bytes) AS compressed_bytes, sum(data_uncompressed_bytes) AS uncompressed_bytes, "
        "max(level) AS max_level, min(modification_time) AS oldest_part, max(modification_time) AS newest_part "
        f"FROM system.parts WHERE active AND {table_filter(database, table)} "
        f"GROUP BY partition ORDER BY partition DESC LIMIT {MAX_ROWS}"
    )


def column_stats_query(database: str, table: str) -> str:
    return (
        "SELECT name, type, default_kind, compression_codec, data_compressed_bytes, data_uncompressed_bytes, "
        "round(data_uncompressed_bytes / nullIf(data_compressed_bytes, 0), 2) AS compression_ratio, marks_bytes, "
        "is_in_partition_key, is_in_sorting_key, is_in_primary_key "
        f"FROM system.columns WHERE {table_filter(database, table)} "
        f"ORDER BY data_compressed_bytes DESC LIMIT {MAX_ROWS}"
    )


def skip_indices_query(database: str, table: str) -> str:
    return (
        "SELECT name, type, expr, granularity, data_compressed_bytes, data_uncompressed_bytes "
        f"FROM system.data_skipping_indices WHERE {table_filter(database, table)} ORDER BY name LIMIT {MAX_ROWS}"
    )


def mutations_query(database: str, table: str) -> str:
    return (
        "SELECT mutation_id, command, create_time, is_done, parts_to_do, latest_failed_part, "
        "latest_fail_time, latest_fail_reason "
        f"FROM system.mutations WHERE {table_filter(database, table)} ORDER BY create_time DESC LIMIT 100"
    )


def merges_query(database: str, table: str, all_replicas: bool) -> str:
    return (
        "SELECT hostName() AS host, partition_id, elapsed, progress, num_parts, result_part_name, "
        "total_size_bytes_compressed, rows_read, rows_written, memory_usage, merge_type, is_mutation "
        f"FROM {system_table('merges', all_replicas)} WHERE {table_filter(database, table)} "
        f"ORDER BY elapsed DESC LIMIT {MAX_ROWS}"
    )


def query_log_query(args: argparse.Namespace, database: str) -> str:
    hours = args.since_hours
    if not 1 <= hours <= MAX_QUERY_LOG_HOURS:
        raise ValueError(f"--since-hours must be between 1 and {MAX_QUERY_LOG_HOURS}")
    if not 1 <= args.top <= MAX_QUERY_LOG_TOP:
        raise ValueError(f"--top must be between 1 and {MAX_QUERY_LOG_TOP}")
    conditions = [
        f"event_date >= toDate(now() - INTERVAL {hours} HOUR)",
        f"event_time >= now() - INTERVAL {hours} HOUR",
        "is_initial_query",
        f"http_user_agent != {sql_literal(USER_AGENT)}",
        "type IN ('ExceptionBeforeStart', 'ExceptionWhileProcessing')" if args.failed else "type = 'QueryFinish'",
    ]
    if args.table:
        conditions.append(f"has(tables, {sql_literal(f'{database}.{args.table}')})")
    if args.query_kind:
        conditions.append(f"query_kind = {sql_literal(args.query_kind)}")
    if args.db_user:
        conditions.append(f"user = {sql_literal(args.db_user)}")
    columns = [
        "normalized_query_hash",
        "any(query_kind) AS query_kind",
        "groupUniqArray(5)(user) AS users",
        "count() AS executions",
        "sum(query_duration_ms) AS total_ms",
        "round(avg(query_duration_ms)) AS avg_ms",
        "round(quantile(0.95)(query_duration_ms)) AS p95_ms",
        "max(query_duration_ms) AS max_ms",
        "sum(read_rows) AS read_rows_total",
        "sum(read_bytes) AS read_bytes_total",
        "round(avg(read_rows)) AS avg_read_rows",
        "round(avg(result_rows)) AS avg_result_rows",
        "max(memory_usage) AS max_memory_bytes",
        "round(avg(memory_usage)) AS avg_memory_bytes",
        "groupUniqArray(10)(arrayJoin(tables)) AS tables",
        "min(event_time) AS first_seen",
        "max(event_time) AS last_seen",
        "substring(any(query), 1, 2000) AS sample_query",
    ]
    if args.failed:
        columns += ["groupUniqArray(5)(exception_code) AS exception_codes", "substring(any(exception), 1, 1000) AS sample_exception"]
    return (
        f"SELECT {', '.join(columns)} FROM {system_table('query_log', args.all_replicas)} "
        f"WHERE {' AND '.join(conditions)} GROUP BY normalized_query_hash "
        f"ORDER BY {QUERY_LOG_SORTS[args.sort]} DESC LIMIT {args.top}"
    )


def audit_query(args: argparse.Namespace, database: str) -> str:
    if args.query_log:
        return query_log_query(args, database)
    if args.table_stats:
        return table_stats_query(database, require_table(args, "--table-stats"))
    if args.partition_stats:
        return partition_stats_query(database, require_table(args, "--partition-stats"))
    if args.column_stats:
        return column_stats_query(database, require_table(args, "--column-stats"))
    if args.skip_indices:
        return skip_indices_query(database, require_table(args, "--skip-indices"))
    if args.mutations:
        return mutations_query(database, require_table(args, "--mutations"))
    if args.merges:
        return merges_query(database, require_table(args, "--merges"), args.all_replicas)
    return catalog_query(args, database)


def build_query(args: argparse.Namespace, database: str) -> str:
    if args.query is not None or args.query_file:
        source = args.query if args.query is not None else args.query_file.read_text(encoding="utf-8")
        query = validate(source)
        return f"{EXPLAIN_PREFIXES[args.explain]} {query}" if args.explain else query
    if args.explain:
        raise ValueError("--explain needs --query or --query-file")
    return validate(audit_query(args, database), generated_catalog_query=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS, help="Environment to query")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--query")
    source.add_argument("--query-file", type=Path)
    source.add_argument("--list-databases", action="store_true", help="List databases visible to the account")
    source.add_argument("--list-tables", action="store_true", help="List tables in --database")
    source.add_argument("--schema", action="store_true", help="Return the CREATE TABLE definition for --database --table")
    source.add_argument("--table-stats", action="store_true", help="Engine, keys, row count, size and part count of --table")
    source.add_argument("--partition-stats", action="store_true", help="Active parts, rows and bytes per partition of --table")
    source.add_argument("--column-stats", action="store_true", help="Per-column type, codec, size and key membership for --table")
    source.add_argument("--skip-indices", action="store_true", help="Data-skipping indices defined on --table")
    source.add_argument("--mutations", action="store_true", help="Recent mutations on --table, including unfinished and failed ones")
    source.add_argument("--merges", action="store_true", help="Merges currently running on --table")
    source.add_argument("--query-log", action="store_true", help="Query patterns from system.query_log grouped by normalized query")
    parser.add_argument("--database", help="Database for a catalog or audit helper (default: the connection's database)")
    parser.add_argument("--table", help="Table for --schema and the table audit modes; optional filter for --query-log")
    parser.add_argument("--explain", choices=sorted(EXPLAIN_PREFIXES), help="Return the plan (with index use), read estimate or pipeline of --query instead of running it")
    parser.add_argument("--since-hours", type=int, default=24, help=f"--query-log window in hours (1-{MAX_QUERY_LOG_HOURS})")
    parser.add_argument("--top", type=int, default=20, help=f"--query-log patterns to return (1-{MAX_QUERY_LOG_TOP})")
    parser.add_argument("--sort", choices=sorted(QUERY_LOG_SORTS), default="total_time", help="--query-log ordering")
    parser.add_argument("--failed", action="store_true", help="--query-log: failed queries instead of finished ones")
    parser.add_argument("--query-kind", choices=["Select", "Insert", "Alter", "Create", "Drop", "System"], help="--query-log: only this query kind")
    parser.add_argument("--db-user", help="--query-log: only queries run by this ClickHouse user")
    parser.add_argument("--all-replicas", action="store_true", help="--query-log and --merges: read every replica of the Cloud service")
    parser.add_argument("--timeout", type=float, default=35)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        secrets = load_credentials(args.env, "clickhouse", ("url", "user", "password"), ("database",))
        connection_database = secrets.get("database", DEFAULT_DATABASE)
        query = build_query(args, args.database or connection_database)
        print(execute(secrets["url"], secrets["user"], secrets["password"], connection_database, query, args.timeout), end="")
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
