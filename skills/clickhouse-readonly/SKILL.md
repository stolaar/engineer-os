---
name: clickhouse-readonly
description: Run bounded, read-only ClickHouse investigations through a guarded helper. Use when inspecting ClickHouse data during an investigation, or auditing table schemas, query plans and query-log performance.
---

## Outcome

Run one small `SELECT` query at a time and return JSON rows without allowing database mutation.

## Connection

Pass `--env <name>` on every call. Use `dev` unless the user names another environment; the helper rejects environments it does not support and lists the supported ones.

The helper reads its own credentials (`url`, `user`, `password`, and optional `database` of the environment's `clickhouse` section) from the shared credentials file. Never look for, open, print, or source that file, and never pass credentials as arguments or environment variables. If the helper reports that the file or a section is missing, tell the user the exact message and wait for them to fix it.

Connection errors and what they mean:

- `ClickHouse url in the credentials file must be an http(s) URL`: the file holds a native-protocol or host-only value; ask the user to fix it.
- `EOF occurred in violation of protocol`: `https://` against a plain-HTTP port, or a VPN/proxy problem; report it and ask the user.
- `Unknown table expression identifier ... Maybe you meant <db>.<table>?`: the table needs a database prefix; use the suggested one.

## Run

```sh
python3 scripts/clickhouse_readonly.py --env dev --query \
  'SELECT * FROM events WHERE account_id = '\''example'\'' LIMIT 50'
```

Use `--query-file` for a saved investigation query. Every query must be a single `SELECT` or `WITH … SELECT`, have a literal `LIMIT` no greater than 1,000, and contain no comments or mutation keywords. The keyword guard also rejects `SYSTEM`, `FORMAT`, `SET`, and `INTO` anywhere in a hand-written query, so use the catalog modes below instead of querying `system.*` directly. The helper sends ClickHouse `readonly=1`, caps execution at 30 seconds, caps result rows, and uses `JSONEachRow` output. These client controls complement, but do not replace, a ClickHouse account configured as read-only.

Run one helper call per tool call. Chained multi-query shell commands are more likely to be refused by the host permission system.

## Catalog helpers

Use the catalog modes before writing an investigation query. Start with `--list-databases`; an empty `--list-tables` result usually means the database name is wrong, not that the account lacks access.

```sh
python3 scripts/clickhouse_readonly.py --env dev --list-databases
python3 scripts/clickhouse_readonly.py --env dev --list-tables
python3 scripts/clickhouse_readonly.py --env dev --schema --table events
```

The connection's database (`database` in the credentials section, else `default`) is where unqualified table names resolve; `--database` overrides it for `--list-tables` and `--schema`. `--list-databases` returns database names. `--list-tables` returns table names, engines, and comments. `--schema` returns ClickHouse's stored `CREATE TABLE` definition. All issue generated, bounded `SELECT` queries against `system.*`; database and table values are treated as SQL literals.

## Audit helpers

Use these for schema and performance work instead of querying `system.*` yourself. Each takes `--table` (and `--database` to override the default).

```sh
python3 scripts/clickhouse_readonly.py --env dev --table-stats --table events
python3 scripts/clickhouse_readonly.py --env dev --column-stats --table events
python3 scripts/clickhouse_readonly.py --env dev --partition-stats --table events
python3 scripts/clickhouse_readonly.py --env dev --query-log --table events --since-hours 24 --sort total_time --top 20
python3 scripts/clickhouse_readonly.py --env dev --explain plan --query 'SELECT … LIMIT 100'
```

| Mode | Returns | Source |
|---|---|---|
| `--table-stats` | engine, partition/sorting/primary key, total rows, compressed and uncompressed bytes, part count | `system.tables` |
| `--column-stats` | per column: type, codec, compressed/uncompressed bytes, ratio, partition/sorting/primary-key membership | `system.columns` |
| `--partition-stats` | per partition: active parts, rows, bytes, max merge level, part ages | `system.parts` |
| `--skip-indices` | data-skipping indices: type, expression, granularity, size | `system.data_skipping_indices` |
| `--mutations` | last 100 mutations: command, done, parts left, last failure | `system.mutations` |
| `--merges` | merges running now | `system.merges` |
| `--query-log` | query patterns grouped by `normalized_query_hash`: executions, total/avg/p95/max ms, rows and bytes read, result rows, memory, users, tables, a sample query | `system.query_log` |
| `--explain plan\|estimate\|pipeline` with `--query` | `EXPLAIN indexes = 1` (parts and granules each index keeps), `EXPLAIN ESTIMATE` (parts, rows, marks to read) or the pipeline, without running the query | the query |

`--query-log` options: `--since-hours` (1–168, default 24), `--top` (1–100, default 20), `--sort total_time|p95_time|read_bytes|memory|executions`, `--failed` (exceptions instead of finished queries, with codes and a sample message), `--query-kind Select|Insert|…`, `--db-user`, and `--table` (queries that touched that table). It counts only initial queries and leaves out the helper's own. On ClickHouse Cloud, `system.query_log` and `system.merges` are per replica; add `--all-replicas` to read the whole service.

`--explain` validates the inner query with the same rules as `--query`, including the `LIMIT`.

Access verified on `dev` 2026-11-25 (account version 26.6): `--table-stats`, `--column-stats`, `--schema` and `--explain` work. `--partition-stats`, `--skip-indices`, `--mutations`, `--merges` and `--query-log` fail with `ACCESS_DENIED ... grant SELECT ON system.<table>`. Report that message to the user. The fix is a grant on the account, not a different query.

Do not guess table or column names: use the catalog helpers, the project's schema files, or ask.

The helper intentionally has no write mode, no multi-statement support, and no bypass for its query bound. Use a separate, explicitly authorized workflow for administrative or mutation work.
