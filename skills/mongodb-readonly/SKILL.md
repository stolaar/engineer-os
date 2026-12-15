---
name: mongodb-readonly
description: Read MongoDB documents through a bounded, read-only helper (find, count, list collections). Use when inspecting MongoDB data during an investigation, or when looking up configuration documents needed to pick test data.
---

## Outcome

Read a few documents, count matches, or list collections without allowing mutation or server-side JavaScript.

## Connection

Pass `--env <name>` on every call. Use `dev` unless the user names another environment; the helper rejects environments it does not support and lists the supported ones.

The helper reads its own credentials (`uri` and `database` of the environment's `mongodb` section) from the shared credentials file. Never look for, open, print, or source that file, and never pass credentials as arguments or environment variables. If the helper reports that the file or a section is missing, tell the user the exact message and wait for them to fix it.

The helper starts `mongosh` without a connection string argument and hands it the connection only through its own process environment.

Run one helper call per tool call and write large output to the scratchpad instead of printing it.

## Run

```sh
python3 scripts/mongodb_readonly.py --env dev --list-collections

python3 scripts/mongodb_readonly.py --env dev --count --collection orders \
  --filter '{"status": "open"}'

python3 scripts/mongodb_readonly.py --env dev --find --collection orders \
  --filter '{"status": "open", "created_at": {"$gte": {"$date": "2026-11-01T00:00:00.000Z"}}}' \
  --projection '{"customer_id": 1, "status": 1, "created_at": 1}' \
  --sort '{"created_at": -1}' --limit 10
```

- `--list-collections` returns the non-system collection names of the database.
- `--count` runs `countDocuments` on `--collection` with `--filter`. Count before reading when a filter may be broad.
- `--find` reads `--collection` with `--filter`, optional `--projection` and `--sort`, and `--limit` (default 5, at most 20). Always project the fields you need; large documents flood the output. Projection paths can select single entries of a map, such as `{"data.17472": 1}`.
- `--filter`, `--projection` and `--sort` are Extended JSON objects. Use `{"$oid": "..."}` for ObjectIds, `{"$date": "2026-11-01T00:00:00.000Z"}` for dates, and `{"$numberDouble": "..."}` for numbers stored as doubles that JSON would round. Wrap them in single quotes in the shell.

Do not guess collection or field names: list collections first, then read one document with a narrow projection to learn its shape.

## Bounds

The only operations are `find`, `countDocuments` and listing collection names. Collection names must be plain names outside `system.*`. Filters, projections and sorts are rejected when they contain `$where`, `$function` or `$accumulator`, so no query can run server-side JavaScript. `--find` returns at most 20 documents, and every query carries a server-side `maxTimeMS` equal to `--timeout`. It has no aggregation, write, delete, or administrative mode. Use a separate, explicitly authorized workflow for anything else.
