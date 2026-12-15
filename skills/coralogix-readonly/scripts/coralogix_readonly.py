#!/usr/bin/env python3
"""Run one bounded, read-only Coralogix log query."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from credentials import load_credentials


ENVIRONMENTS = ("dev", "prod")
QUERY_PATH = "/api/v1/dataprime/query"
SYNTAXES = {"lucene": "QUERY_SYNTAX_LUCENE", "dataprime": "QUERY_SYNTAX_DATAPRIME"}
TIERS = {"frequent": "TIER_FREQUENT_SEARCH", "archive": "TIER_ARCHIVE"}
MAX_WINDOW = timedelta(days=7)
MAX_LIMIT = 2_000
DEFAULT_LIMIT = 100
USER_AGENT = "coralogix-readonly/1.0"


def utc_timestamp(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"Invalid ISO-8601 timestamp: {value}") from error
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("Timestamp must include a timezone, for example Z")
    return parsed.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def iso_now(offset: timedelta = timedelta()) -> str:
    return (datetime.now(UTC) - offset).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def dataprime_string(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def scope_clauses(syntax: str, applications: Iterable[str], subsystems: Iterable[str]) -> list[str]:
    clauses = []
    for label, values in (("applicationname", list(applications)), ("subsystemname", list(subsystems))):
        if not values:
            continue
        if syntax == "lucene":
            clauses.append("(" + " OR ".join(f"$l.{label}:{json.dumps(value)}" for value in values) + ")")
        else:
            clauses.append("(" + " || ".join(f"$l.{label} == {dataprime_string(value)}" for value in values) + ")")
    return clauses


def build_query(syntax: str, query: str, applications: list[str], subsystems: list[str], limit: int) -> str:
    clauses = scope_clauses(syntax, applications, subsystems)
    if syntax == "lucene":
        return " AND ".join([*clauses, f"({query})"]) if clauses else query
    scoped = f"source logs | filter {' && '.join(clauses)} | {query}" if clauses else query
    return f"{scoped} | limit {limit}"


def parse_response(lines: Iterable[str]) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"Line {line_number} is not valid JSON") from error
        if not isinstance(item, dict):
            continue
        if "error" in item:
            raise RuntimeError(f"Coralogix query failed: {json.dumps(item['error'])[:1000]}")
        if "warning" in item:
            warnings.append(json.dumps(item["warning"], sort_keys=True)[:1000])
            continue
        results = item.get("result", {}).get("results") if isinstance(item.get("result"), dict) else None
        if isinstance(results, list):
            rows.extend(row for row in results if isinstance(row, dict))
    return rows, warnings


def user_data(row: dict[str, Any]) -> Any:
    value = row.get("userData", row)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def query_endpoint(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.path.strip("/") or parts.query or parts.fragment:
        raise ValueError("Coralogix url in the credentials file must be an https API base URL, for example https://api.<region>.coralogix.com")
    return urlunsplit(("https", parts.netloc, QUERY_PATH, "", ""))


def execute(environment: str, query: str, syntax: str, start: str, end: str, tier: str, limit: int, timeout: float) -> list[str]:
    credentials = load_credentials(environment, "coralogix", ("api_key", "url"))
    payload = {
        "query": query,
        "metadata": {"syntax": SYNTAXES[syntax], "startDate": start, "endDate": end, "tier": TIERS[tier], "limit": limit},
    }
    request = Request(
        query_endpoint(credentials["url"]),
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {credentials['api_key']}", "Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return [line.decode("utf-8") for line in response.readlines()]
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Coralogix returned HTTP {error.code}: {body}") from error
    except URLError as error:
        raise RuntimeError(f"Could not reach Coralogix: {error.reason}") from error


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS, help="Environment whose logs to query")
    parser.add_argument("--syntax", choices=sorted(SYNTAXES), default="dataprime")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--query", help="Lucene query, or a DataPrime pipeline starting with 'source logs'")
    source.add_argument("--query-file", type=Path)
    parser.add_argument("--start", type=utc_timestamp, default=iso_now(timedelta(hours=1)), help="Inclusive ISO-8601 time (default: an hour ago)")
    parser.add_argument("--end", type=utc_timestamp, default=iso_now(), help="Exclusive ISO-8601 time (default: now)")
    parser.add_argument("--tier", choices=sorted(TIERS), default="frequent")
    parser.add_argument("--application", action="append", default=[], help="Coralogix application to include; may be repeated")
    parser.add_argument("--subsystem", action="append", default=[], help="Coralogix subsystem to include; may be repeated")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"Rows to return (1-{MAX_LIMIT})")
    parser.add_argument("--input", type=Path, help="Read a saved API-response NDJSON instead of making a request")
    parser.add_argument("--timeout", type=float, default=60, help="HTTP timeout in seconds")
    args = parser.parse_args(argv)
    if args.query_file:
        args.query = args.query_file.read_text(encoding="utf-8").strip()
    if not args.query:
        parser.error("the query is empty")
    if args.start >= args.end:
        parser.error("--start must be before --end")
    if parse_time(args.end) - parse_time(args.start) > MAX_WINDOW:
        parser.error(f"the window must not exceed {MAX_WINDOW.days} days")
    if not 1 <= args.limit <= MAX_LIMIT:
        parser.error(f"--limit must be between 1 and {MAX_LIMIT}")
    if args.syntax == "dataprime" and (args.application or args.subsystem) and args.query.lstrip().startswith("source"):
        parser.error("with --application or --subsystem, give the DataPrime pipeline without its 'source logs' stage")
    return args


def main() -> int:
    args = parse_args()
    query = build_query(args.syntax, args.query, args.application, args.subsystem, args.limit)
    try:
        lines = args.input.read_text(encoding="utf-8").splitlines() if args.input else execute(
            args.env, query, args.syntax, args.start, args.end, args.tier, args.limit, args.timeout,
        )
        rows, warnings = parse_response(lines)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    report = {
        "environment": args.env,
        "syntax": args.syntax,
        "query": query,
        "start": args.start,
        "end": args.end,
        "tier": args.tier,
        "returned": min(len(rows), args.limit),
        "truncated": len(rows) >= args.limit,
        "coralogix_warnings": warnings,
        "rows": [user_data(row) for row in rows[: args.limit]],
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
