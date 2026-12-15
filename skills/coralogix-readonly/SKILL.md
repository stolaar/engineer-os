---
name: coralogix-readonly
description: Run one bounded, read-only Coralogix log query (DataPrime or Lucene) through a guarded helper. Use when an investigation needs log events, counts or aggregations from Coralogix.
---

## Outcome

Run one Coralogix query over a bounded window and return its rows as JSON. Prefer DataPrime aggregations for counts and rates; download raw events only to pick samples.

## Connection

Pass `--env <name>` on every call. Use `dev` unless the user names another environment; the helper rejects environments it does not support and lists the supported ones.

The helper reads its own API key and region URL (the environment's `coralogix` section) from the shared credentials file. Never look for, open, print, or source that file, and never pass credentials as arguments or environment variables. If the helper reports that the file or a section is missing, tell the user the exact message and wait for them to fix it.

Run one helper call per tool call and write large output to the scratchpad.

## Run

```sh
python3 scripts/coralogix_readonly.py --env dev \
  --application my-app --subsystem my-service-dev \
  --query 'filter $m.severity == ERROR | groupby $d.logger aggregate count() as events | orderby events desc' \
  --start 2026-11-25T09:00:00Z --end 2026-11-25T10:00:00Z

python3 scripts/coralogix_readonly.py --env dev --syntax lucene \
  --query 'log.label:"PaymentProcessor" AND log.status:"failed"' --limit 20 \
  --start 2026-11-25T09:00:00Z --end 2026-11-25T09:15:00Z > "$SCRATCH/events.json"
```

- `--syntax dataprime` (default) or `lucene`. A DataPrime query is a full pipeline (`source logs | filter … | …`). With `--application` or `--subsystem`, leave out `source logs | ` and give only the stages after it; the helper adds the source and scope filter.
- `--application` and `--subsystem` are repeatable; several values are combined with `OR`. Without them the query covers every source the API key can read, so keep the window short until you know the sources.
- `--start` / `--end`: ISO-8601 with a timezone. The default is the last hour, and the window can be at most 7 days. Use `--tier archive` for data outside frequent search.
- `--limit` (default 100, at most 2,000) caps the rows. The helper also appends `| limit <n>` to DataPrime queries.
- `--query-file` reads the query from a file; `--input` parses a saved API-response NDJSON without a request.

The output has `rows` (each row's `userData` decoded), `returned`, `truncated` (true when the limit was reached, so there may be more), and `coralogix_warnings`. A warning such as a result limit means counts may be incomplete: narrow the window or scope, or aggregate on the Coralogix side, and say so in the answer.

## Writing queries

- Fields: `$d.<path>` is the log body (for example `$d.log.label`), `$l.applicationname` / `$l.subsystemname` are labels, `$m.severity` and `$m.timestamp` are metadata.
- Count with `aggregate count() as events`, group with `groupby <expr> aggregate …`, bucket over time with `groupby $m.timestamp / 10m as bucket aggregate …`.
- Coralogix lowercases grouped string values.
- Do not guess field names: download two or three raw events over a short window first and read their shape.

## Bounds

The helper only sends queries to the Coralogix DataPrime query endpoint of the configured region, which cannot change data. It caps the window, the row count and the HTTP timeout. It has no mode that changes alerts, dashboards, parsing rules or retention.
