# `infra-flow-sim` Model Reference

A model is a single YAML or JSON object. Unknown keys at any level are rejected during validation.

## Top-level fields

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `name` | string | yes | Model title (also used as the HTML `<title>`). |
| `description` | string | no | Human-readable summary. Document any traffic/capacity scale factor here. |
| `window` | object | no | Simulation window (`start`, `hours`, `seed`, `bucket_minutes`). |
| `params` | map | no | Named parameters (`[A-Za-z_][A-Za-z0-9_]*`) usable via `$name` or `=expr`. |
| `variants` | map | no | Named parameter override sets (`baseline` is reserved for default `params`). |
| `nodes` | array | no | List of `source`, `service`, `stream`, and `consumer` nodes. |
| `edges` | array | no | Directed connections between nodes. |
| `faults` | array | no | Scheduled `outage` or `slowdown` windows on nodes. |
| `checks` | array | no | Pass/fail assertions evaluated per variant. |
| `observed` | array | no | Real-world observations for calibration and fit scoring. |
| `guardrails` | array | no | Static configuration invariants checked during `validate` and `simulate`. |

### `window`

| Field | Default | Range | Description |
| --- | --- | --- | --- |
| `start` | `"2026-01-01T00:00:00Z"` | ISO-8601 | Simulation start timestamp (UTC). |
| `hours` | `24` | `0.01..336` | Total simulated duration in hours. |
| `seed` | `1` | finite number | Seed for the deterministic mulberry32 PRNG. Same seed = identical run. |
| `bucket_minutes` | `15` | `0.1..1440` | Time-series aggregation bucket width in minutes. |

## Parameters, References, and Expressions

Each entry in `params.<name>` can be a bare scalar (`number | boolean | string`) or an object:

| Field | Type | Description |
| --- | --- | --- |
| `value` | number \| boolean \| string | **Required.** Baseline value. |
| `range` | `[min, max]` | Numeric slider bounds (`min < max`). Required when `calibrate: true`. |
| `step` | number (`> 0`) | Slider and `sweep` step size. |
| `options` | scalar[] | Renders a dropdown select in the UI. Must include `value`. |
| `unit` | string | Display unit next to the slider value (e.g. `"/s"`, `"s"`, `"x"`). |
| `label` | string | Display label in the UI (defaults to parameter name). |
| `group` | string | Accordion/section group in the UI. |
| `source` | string | Provenance note (e.g. `"HPA"`, `"assumed from p95"`). Values starting with `"assumed"` (case-insensitive) are highlighted in the UI. |
| `calibrate` | boolean | Include this parameter in `flowsim.ts calibrate`. Requires `range`. |

### `$param` and `=expr`

Any field inside `nodes`, `edges`, or `faults` may reference parameters:
- `"$param_name"` resolves directly to the parameter's scalar value.
- `"=<expression>"` evaluates a safe expression against `params`:
  - Operators: `||`, `&&`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `+`, `-`, `*`, `/`, `%`, unary `-`, unary `!`, ternary `c ? a : b`, parentheses.
  - Literals: numbers, `true`/`false`, single-quoted `'strings'`.
  - Functions: `min(...)`, `max(...)`, `ceil(x)`, `floor(x)`, `round(x)`, `abs(x)`.

### `variants`

```yaml
variants:
  more_replicas:
    description: "One more Postgres read replica"
    params:
      db_replicas: 2
```

`"baseline"` is reserved for the unmodified `params`. Every key in `params` must exist in top-level `params`.

## Time Formats

Used in `steps[].at`, `bursts[].at`, `faults[].from/to`, `checks[].from/to`, `observed[].from/to`, and CLI `--from`/`--to`:
- **Seconds offset** (number): seconds from `window.start` (e.g. `3600`). Allowed in `steps`, `bursts`, `faults`.
- **`"HH:MM"` (UTC)**: wall-clock time on the `window.start` date; if earlier than `window.start`, wraps to the next day (+24h).
- **ISO-8601 timestamp**: e.g. `"2026-11-27T19:00:00Z"`.

## Distributions (`Dist`)

Used by `service_time` and `service.ops.<name>`:
- Bare number `0.05` — shorthand for `{ dist: const, value: 0.05 }` (seconds).
- `{ dist: const, value: <s >= 0> }`
- `{ dist: exp, mean: <s >= 0> }`
- `{ dist: lognormal, p50: <s > 0>, p95: <s >= p50> }`
- `{ dist: uniform, min: <s >= 0>, max: <s >= min> }`

## Nodes

Common fields on every node:

| Field | Default | Description |
| --- | --- | --- |
| `id` | required | Unique identifier matching `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`. |
| `type` | required | One of `source`, `service`, `stream`, `consumer`. |
| `label` | `id` | Display name in the diagram and tables. |
| `kind` | same as `type` | Visual category: `service`, `datastore`, `cache`, `gateway`, `worker`, `queue`, `stream`, `source`, `consumer`, `external`. |
| `enabled` | `true` | Disabled sources emit no traffic. |
| `cost_per_pod_hour` | `0` | Hourly compute cost per active pod (`service` and `consumer`). |

### `type: source`

Generates requests as a non-homogeneous Poisson process (via thinning). Each source has its own key namespace.

| Field | Default | Description |
| --- | --- | --- |
| `rate` | required (`>= 0`) | Base arrival rate (requests/second). |
| `hourly` | `null` | Array of 24 non-negative multipliers indexed by UTC hour (`0..23`). |
| `steps` | `[]` | Array of `{ at, rate }` — replaces the base rate from `at` onward. |
| `bursts` | `[]` | Array of `{ at, duration_s, multiplier }` — multiplies rate during `[at, at + duration_s)`. |
| `ops` | `[{ name: default, weight: 1, keys: 1, records: 1 }]` | Weighted operation mix. `keys` is the distinct key space size per op; `records` is records per emitted message. |

### `type: service`

Models a pool of pods with concurrency slots, optional queue, rate limiter, key-cardinality limiter, autoscaler, and downstream calls.

| Field | Default | Description |
| --- | --- | --- |
| `pods` (alias `replicas`) | `1` (`1..10000`) | Starting number of pods. |
| `concurrency` | `1` | Fixed integer (`>= 1`) per pod, or `{ adaptive: { start, min, max, target_latency_s, decrease } }`. Adaptive cuts limit by `decrease` (default `0.3`) on slow (`> target_latency_s`) or failed requests, and grows by `1 / limit` on fast successes. |
| `queue_cap` | `0` | Per-pod waiting queue capacity (`>= 0`), or `"limit"` to track the current concurrency limit. |
| `overflow_reason` | `"overflow"` | Rejection reason recorded when the queue is full (e.g. `"busy"`, `"too_many_connections"`). |
| `service_time` | `0` | Base service-time `Dist` (seconds). |
| `per_record_s` | `0` | Additional service time per record in the request/batch. |
| `ops` | `{}` | Map of `<op_name>: Dist` overriding `service_time` for specific operations. |
| `queue_timeout_s` | `null` | Drop queued requests waiting longer than this (`rejected.queue_timeout`). |
| `rate_limit` | `null` | `{ rps, burst? }` token bucket shared across the service (`rejected.rate_limited`). `burst` defaults to `max(1, rps)`. |
| `key_limit` | `null` | `{ max_distinct, reason? }` rejects a batch containing more than `max_distinct` unique keys (default reason `"too_many_keys"`). |
| `error_rate` | `0` (`0..1`) | Intrinsic service failure probability (`failed.service_error`). |
| `retry_after_s` | `null` | Hint returned to callers with `retry.honor_retry_after: true`. |
| `autoscale` | `null` | HPA-style autoscaler: `{ min?, max, target_utilization?, interval_s?, up_lag_s?, down_after_s? }` (defaults: `min=pods`, `target_utilization=0.7`, `interval_s=60`, `up_lag_s=120`, `down_after_s=600`). |
| `lb` | `"round_robin"` | Pod load balancing: `round_robin`, `random`, or `least`. |

### `type: stream`

Partitioned message broker (e.g. Kafka topic). Delivers an independent copy to each subscribed `consumer`.

| Field | Default | Description |
| --- | --- | --- |
| `partitions` | `1` (`1..10000`) | Partition count; messages route by key hash. |
| `retention_s` | `604800` (7d) | Retention window in seconds; unconsumed older messages expire (`expired`). |

### `type: consumer`

Reads from exactly one `stream`, assigns partitions across `pods`, batches records, and calls downstream services.

| Field | Default | Description |
| --- | --- | --- |
| `pods` | `1` (`1..10000`) | Consumer instances in the group. |
| `max_records` | `500` | Maximum records per batch before flushing. |
| `max_wait_s` | `1` | Maximum linger time (seconds) before flushing a partial batch. |
| `service_time` | `0` | Per-batch processing `Dist`. |
| `per_record_s` | `0` | Additional processing time per record in the batch. |
| `on_failure` | `{ policy: retry, attempts: 3, backoff_s: 1, max_backoff_s: 60, then: dlq }` | What happens when a downstream call fails: `commit` (drop batch, increment `lost`), `retry` (exponential backoff up to `attempts`, then `dlq` or `commit`), or `block` (keep retrying until downstream succeeds, growing `lag`). |

## Edges

Edge IDs are `<from>-><to>` and must be unique among enabled edges.

| Field | Default | Description |
| --- | --- | --- |
| `from`, `to` | required | Node IDs. Sources cannot be targets; consumers only subscribe from streams. |
| `mode` | `"call"` | `"call"` (synchronous, executed in declared order) or `"async"` (fire-and-forget). Automatically inferred as `"publish"` (to a stream) or `"subscribe"` (from a stream). |
| `label` | `""` | Optional edge annotation. |
| `p` | `1` (`0..1`) | Probability the edge is taken (e.g. cache miss ratio). |
| `timeout_s` | `null` | Per-attempt call timeout in seconds (`failed.timeout`). |
| `retry` | `null` | `{ attempts?, backoff_s?, max_backoff_s?, jitter?, on?, honor_retry_after? }` (defaults: `attempts=0`, `backoff_s=0.1`, `max_backoff_s=10`, `jitter=true`, `on=null` (all reasons), `honor_retry_after=false`). |
| `error_rate` | `0` (`0..1`) | Transport/network error probability (`failed.network_error`). |
| `pool_size` | `null` | Per-caller-pod connection pool cap (`>= 1`). |
| `ops` | `null` | Array of operation names; edge only fires for matching ops. |
| `circuit_breaker` | `null` | `{ failure_ratio?, min_calls?, window_s?, open_s? }` (defaults: `0.5`, `20`, `10`, `30`). Rejects with `circuit_open` while open. |
| `enabled` | `true` | Disabled edges are omitted from the built model. |

Synchronous (`call`) edges must be acyclic; validation rejects cycles.

## Faults

```yaml
faults:
  - { node: postgres, type: slowdown, from: "19:15", to: "19:45", factor: 3 }
  - { node: cache, type: outage, from: "20:00", to: "20:05" }
```

| Field | Description |
| --- | --- |
| `node` | Target node ID. |
| `type` | `"outage"` (rejects with `outage`) or `"slowdown"` (multiplies service time by `factor`). |
| `from`, `to` | Time window (seconds offset, `"HH:MM"` UTC, or ISO). |
| `factor` | Slowdown multiplier (default `1`). |

## Checks, Observed Values, and Guardrails

### `checks`

| Field | Default | Description |
| --- | --- | --- |
| `metric` | required | Metric name (see below). |
| `op` | required | `<`, `<=`, `>`, `>=`, or `==`. |
| `value` | required | Numeric threshold. |
| `from`, `to` | `null` | Optional time sub-window (`"HH:MM"` or ISO). |
| `variants` | `null` | Optional list of variant names; `null` applies to all variants. |
| `label` | `"<metric> <op> <value>"` | Human-readable check description. |

### `observed`

| Field | Default | Description |
| --- | --- | --- |
| `metric` | required | Metric name to compare. |
| `value` | required | Real observed value. |
| `variant` | `"baseline"` | Variant under which the observation was measured. |
| `from`, `to` | `null` | Optional time sub-window. |
| `weight` | `1` (`>= 0`) | Weight in squared-relative-error fit score. |
| `note` | `""` | Provenance/context note. |

### `guardrails`

Static invariants evaluated before simulation:

```yaml
guardrails:
  - expr: "api_timeout_s > proxy_target_s * 2"
    level: error # or warning (default)
    message: "The API timeout must leave room for the proxy's target latency"
```

**Guardrail environment names:**
- All top-level `params` by name.
- Every node ID with hyphens replaced by underscores (`my-node` → `my_node`):
  - `service`: `<node>.pods`, `<node>.queue_cap` (`-1` when `"limit"`), `<node>.concurrency`, `<node>.concurrency_min`, `<node>.concurrency_max`, `<node>.target_latency_s` (when adaptive), `<node>.pods_max` (when autoscaled).
  - `consumer`: `<node>.pods`, `<node>.max_records`.
  - `stream`: `<node>.partitions`.
  - `source`: `<node>.rate`.
- Every enabled edge `<from>__<to>` (hyphens replaced by underscores):
  - `<from>__<to>.timeout_s` (`-1` if unset), `<from>__<to>.pool_size` (`-1` if unset), `<from>__<to>.retry_attempts`.

## Metric Naming Scheme

Metrics are addressed as `<prefix>.<name>` where `<prefix>` is a node ID, an edge ID (`<from>-><to>`), or `total`.

### Counters
- **Common:** `.arrivals`, `.completed`, `.rejected` (sum of all `.rejected.<reason>`), `.failed` (sum of all `.failed.<reason>`).
- **Ratios:** `.rejected_ratio`, `.failed_ratio`, `.error_ratio` (`(rejected + failed) / arrivals`, or `/ calls` on edges).
- **Reason breakdowns:** `.rejected.<reason>` (e.g. `rate_limited`, `queue_timeout`, `outage`, `too_many_keys`, or custom `overflow_reason` / `key_limit.reason`), `.failed.<reason>` (e.g. `timeout`, `service_error`, `network_error`, `circuit_open`, or downstream rejection reasons).
- **Source:** `.arrivals.<op>`.
- **Service:** `.scale_up`, `.scale_down`, `.cost`.
- **Stream:** `.published`, `.publish_lost`.
- **Consumer:** `.records_in`, `.batches`, `.delivered`, `.failed_batches`, `.retries`, `.dlq`, `.lost`, `.lost.<reason>`, `.expired`, `.cost`.
- **Edge (`<from>-><to>`):** `.calls`, `.ok`, `.retries`, `.pool_waits`, `.breaker_opened`, `.failed`, `.failed.<reason>`, `.failed_ratio`, `.error_ratio`.
- **Global:** `total.cost`.

### Histograms (`.p50`, `.p90`, `.p95`, `.p99`, `.mean`, `.count`)
- **Source:** `.latency.*` (end-to-end request latency).
- **Service:** `.latency.*`, `.wait.*` (queue wait), `.service.*` (processing time).
- **Consumer:** `.freshness.*` (time from message creation to batch delivery).
- **Edge:** `.latency.*` (per-call latency).

### Gauges (`.mean`, `.max`, `.min`)
- **Source:** `.rate.*`.
- **Service:** `.inflight.*`, `.queue.*`, `.pods.*`, `.utilization.*`, `.limit.*` (adaptive concurrency).
- **Stream:** `.lag.*`.
- **Consumer:** `.lag.*`, `.busy_pods.*`, `.pods.*`.

## Built-in Lint Rules

`validate` and `simulate` automatically emit warnings for:
- Adaptive `target_latency_s >= edge.timeout_s` (callers time out before the limiter sheds).
- Edge retries with `jitter: false` (risk of synchronised retry storms).
- Edge `pool_size` smaller than caller's per-pod concurrency.
- Consumer `pods > stream.partitions` (excess pods stay idle).
- Consumer `on_failure.policy: commit` (drops every record of a failed batch).
- Non-source nodes with no incoming edges.
