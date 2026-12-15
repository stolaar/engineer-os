#!/usr/bin/env python3
"""Read bounded MongoDB documents using host-provided credentials."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

from credentials import load_credentials


ENVIRONMENTS = {
    "dev": {},
    "staging": {},
    "prod": {},
}
COLLECTION_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}$")
FORBIDDEN_OPERATORS = frozenset({"$where", "$function", "$accumulator"})
MAX_FIND_LIMIT = 20
DEFAULT_FIND_LIMIT = 5
MAX_LIST_COLLECTIONS = 500


def json_object(value: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise argparse.ArgumentTypeError(f"Expected a JSON object: {error.msg}") from error
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("Expected a JSON object")
    return parsed


def collection_name(value: str) -> str:
    if not COLLECTION_NAME.fullmatch(value) or value.startswith("system.") or ".system." in value:
        raise argparse.ArgumentTypeError("Expected a plain, non-system collection name")
    return value


def find_forbidden_operator(value: object) -> str | None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if key in FORBIDDEN_OPERATORS:
                return key
            found = find_forbidden_operator(nested)
            if found:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = find_forbidden_operator(nested)
            if found:
                return found
    return None


def compact(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def connect_script() -> str:
    return (
        "const connection = new Mongo(process.env.MONGODB_URI);"
        "const database = connection.getDB(process.env.MONGODB_DATABASE);"
    )


def find_script(
    collection: str,
    query: dict[str, object],
    limit: int,
    timeout_ms: int,
    projection: dict[str, object] | None = None,
    sort: dict[str, object] | None = None,
) -> str:
    cursor = (
        f"database.getCollection({json.dumps(collection)})"
        f".find(EJSON.deserialize({compact(query)}), EJSON.deserialize({compact(projection or {})}))"
    )
    if sort:
        cursor += f".sort(EJSON.deserialize({compact(sort)}))"
    cursor += f".limit({limit}).maxTimeMS({timeout_ms})"
    return connect_script() + f"print(EJSON.stringify({cursor}.toArray()));"


def count_script(collection: str, query: dict[str, object], timeout_ms: int) -> str:
    return connect_script() + (
        f"const total = database.getCollection({json.dumps(collection)})"
        f".countDocuments(EJSON.deserialize({compact(query)}), {{maxTimeMS: {timeout_ms}}});"
        "print(EJSON.stringify({count: total}));"
    )


def list_collections_script() -> str:
    return connect_script() + (
        "const names = database.getCollectionNames().filter((name) => !name.startsWith('system.')).sort();"
        f"print(EJSON.stringify(names.slice(0, {MAX_LIST_COLLECTIONS})));"
    )


def run(script: str, timeout: float, environment: str) -> str:
    secrets = load_credentials(environment, "mongodb", ("uri", "database"))
    try:
        completed = subprocess.run(
            ["mongosh", "--nodb", "--quiet", "--eval", script],
            env={**os.environ, "MONGODB_URI": secrets["uri"], "MONGODB_DATABASE": secrets["database"]},
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as error:
        raise RuntimeError("mongosh is required on the host") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("MongoDB query exceeded the helper timeout") from error
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or "mongosh query failed")
    return completed.stdout


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", required=True, choices=sorted(ENVIRONMENTS), help="Environment to read")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--find", action="store_true", help="Read documents from --collection matching --filter")
    mode.add_argument("--count", action="store_true", help="Count documents in --collection matching --filter")
    mode.add_argument("--list-collections", action="store_true", help="List non-system collection names")
    parser.add_argument("--collection", type=collection_name, help="With --find or --count, the collection to read")
    parser.add_argument("--filter", type=json_object, default={}, help="With --find or --count, an Extended JSON query object")
    parser.add_argument("--projection", type=json_object, help="With --find, an Extended JSON projection object")
    parser.add_argument("--sort", type=json_object, help="With --find, an Extended JSON sort object")
    parser.add_argument("--limit", type=int, default=DEFAULT_FIND_LIMIT, help=f"With --find, documents to return (1-{MAX_FIND_LIMIT})")
    parser.add_argument("--timeout", type=float, default=35)
    args = parser.parse_args()
    if (args.find or args.count) and not args.collection:
        parser.error("--collection is required with --find and --count")
    if not 1 <= args.limit <= MAX_FIND_LIMIT:
        parser.error(f"--limit must be between 1 and {MAX_FIND_LIMIT}")
    for name in ("filter", "projection", "sort"):
        operator = find_forbidden_operator(getattr(args, name))
        if operator:
            parser.error(f"--{name} must not use {operator}")
    return args


def build_script(args: argparse.Namespace) -> str:
    timeout_ms = int(args.timeout * 1000)
    if args.list_collections:
        return list_collections_script()
    if args.count:
        return count_script(args.collection, args.filter, timeout_ms)
    return find_script(args.collection, args.filter, args.limit, timeout_ms, args.projection, args.sort)


def main() -> int:
    args = parse_args()
    try:
        print(run(build_script(args), args.timeout + 5, args.env), end="")
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
