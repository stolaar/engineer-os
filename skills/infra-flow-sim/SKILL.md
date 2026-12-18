---
name: infra-flow-sim
description: Turn any infrastructure or service architecture into a seeded discrete-event simulation and interactive what-if HTML page. Use when capacity planning, stress-testing a design, modelling traffic spikes, backfills, failovers, rate limits, retries, queues, adaptive concurrency, Kafka/stream lag, or autoscaling from a doc, chat description, compose/k8s/terraform files, or config.
---

## Outcome

A validated, parameterised YAML/JSON architecture model, reproducible simulation metrics across variants, and a standalone interactive HTML page (animated flow diagram, parameter sliders that re-run the simulation in the browser, pass/fail checks, calibration fit, charts, and table view). Requires `bun` on `PATH`.

For the full schema, metric names, guardrail environment variables, and time formats, read [`references/model.md`](references/model.md). For a worked multi-path example (gateway, autoscaled API, cache, adaptive proxy, Postgres, Kafka, batch consumer, warehouse, backfill), read [`references/example-storefront.yaml`](references/example-storefront.yaml).

## Steps

1. **Extract the architecture into a model.**
   Write a YAML or JSON model (e.g. in your scratch or target directory) using the four building blocks (`source`, `service`, `stream`, `consumer`), `edges`, `params`, `variants`, `checks`, and `guardrails`.
   - Put every tunable number in `params` with `group`, `label`, `unit`, `range`/`options`, and `source`.
   - Mark any unknown parameter with `source: "assumed ..."` (the UI highlights these) and list them to the user so they can confirm or replace them.
   - Populate `observed` only with real measurements from the user, dashboards, or logs; leave `observed` empty when none exist.
   - **Scale rule:** the engine processes ~1.5M events/s. Keep each variant under ~2s by scaling traffic (`rate`) and capacity (`pods`, `rate_limit.rps`, etc.) down by the same factor when modelling high-volume systems, and record the scale factor in the model's `description`.

2. **Validate and lint.**
   ```sh
   bun scripts/flowsim.ts validate /path/to/model.yaml
   ```
   Fix every schema error and `guardrails` error (`ok: true`, exit `0`) before simulating. Review lint warnings (e.g. `commit` failure policy dropping records, idle consumer pods, unjittered retries, timeout vs adaptive target latency) and keep only those that intentionally represent the real system.

3. **Calibrate against observed values (when present).**
   If the model has `observed` entries and `params` marked `calibrate: true`:
   ```sh
   bun scripts/flowsim.ts calibrate /path/to/model.yaml --max-runs 120
   ```
   Check the fit `score` and `advice`:
   - `< 0.05` (good fit): copy `best.params` into the model.
   - `0.05..0.3` (rough fit): copy `best.params` and state clearly which metrics the model still misses.
   - `>= 0.3` (poor fit): fix the model's topology, distributions, or parameter ranges before trusting any what-if variant.

4. **Simulate all variants.**
   ```sh
   bun scripts/flowsim.ts simulate /path/to/model.yaml
   ```
   Use `--variant NAME` (repeatable) to focus on specific variants, `--from HH:MM --to HH:MM` for a sub-window, `--metrics M1,M2` for extra metrics, and `--out results.json` to save full metrics.

5. **Render the interactive HTML page.**
   ```sh
   bun scripts/flowsim.ts render /path/to/model.yaml \
     --out ~/.local/state/engineer-os/infra-sims/<slug>/index.html
   ```
   Choose a short kebab-case `<slug>`. The file is self-contained (~115 KB) and bundles the same TypeScript engine into a Web Worker so browser slider runs match the CLI. When the local file server on port `3901` is running, share the URL `http://localhost:3901/infra-sims/<slug>/` alongside the file path. Append `#noworker` to the URL only for headless browser screenshots where virtual time does not wait for Web Workers.

6. **Iterate on what-ifs.**
   - Test targeted parameter changes against the unmodified variant (prints `without_set` alongside each check):
     ```sh
     bun scripts/flowsim.ts simulate /path/to/model.yaml --variant baseline --set db_replicas=2 --set gateway_rps=60
     ```
   - Search for the cheapest passing configuration across a parameter grid:
     ```sh
     bun scripts/flowsim.ts sweep /path/to/model.yaml --param db_replicas=1..3 --param proxy_max=2,4,8
     ```
   - Promote promising setups into `variants` and re-render.

## Bounds

- **Never invent `observed` values.** Only record numbers grounded in real measurements; uncalibrated models must be presented as directional what-ifs.
- **Model limits:** this is a discrete-event queueing simulator. It models declared concurrency slots, queues, rate limits, key limits, retries, circuit breakers, timeouts, stream partitions/retention, autoscaling, and faults. It does not simulate unmodelled network bandwidth, CPU/memory/GC contention, lock contention, or hot-key skew beyond what you explicitly encode in service times, error rates, and limits.
- **Event cap:** each run caps at 40M events (`truncated: true` if hit). If truncated, shorten `window.hours` or apply the scale rule so results are complete.
- **Public-repo hygiene:** never commit proprietary or work-specific architecture models into this repository.
