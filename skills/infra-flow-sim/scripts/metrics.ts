import { HIST_BINS, histValue, type Series, type SimResult } from "./engine.ts";
import { buildModel, lint, paramValues, type Check, type Issue, type Model, type RawModel, type Scalar } from "./model.ts";
import { simulate, type SimOptions } from "./engine.ts";

export type Metrics = Record<string, number>;

export function resolveTime(result: SimResult, value: string): number {
  const hhmm = /^(\d{1,2}):(\d{2})$/.exec(value);
  if (hhmm) {
    const start = new Date(result.start_ms);
    const target = Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), start.getUTCDate(), Number(hhmm[1]), Number(hhmm[2]));
    const ms = target < result.start_ms ? target + 86_400_000 : target;
    return (ms - result.start_ms) / 1000;
  }
  const iso = Date.parse(value);
  if (Number.isNaN(iso)) throw new Error(`cannot read time "${value}"`);
  return (iso - result.start_ms) / 1000;
}

export function bucketRange(result: SimResult, from: string | null, to: string | null): [number, number] {
  const b0 = from === null ? 0 : Math.floor(resolveTime(result, from) / result.bucket_s);
  let b1 = result.buckets;
  if (to !== null) {
    let t1 = resolveTime(result, to);
    if (from !== null && t1 <= resolveTime(result, from)) t1 += 86_400;
    b1 = Math.ceil(t1 / result.bucket_s);
  }
  return [Math.max(0, Math.min(result.buckets, b0)), Math.max(0, Math.min(result.buckets, b1))];
}

function quantile(hist: Uint32Array, count: number, q: number): number {
  if (count === 0) return 0;
  const target = q * count;
  let acc = 0;
  for (let i = 0; i < hist.length; i++) {
    acc += hist[i] ?? 0;
    if (acc >= target) return histValue(i);
  }
  return histValue(hist.length - 1);
}

function summarizeSeries(prefix: string, series: Series, b0: number, b1: number, out: Metrics): void {
  let rejected = 0;
  let failed = 0;
  for (const [name, arr] of Object.entries(series.counters)) {
    let sum = 0;
    for (let b = b0; b < b1; b++) sum += arr[b] ?? 0;
    out[`${prefix}.${name}`] = sum;
    if (name.startsWith("rejected.")) rejected += sum;
    if (name.startsWith("failed.")) failed += sum;
  }
  out[`${prefix}.rejected`] = rejected;
  out[`${prefix}.failed`] = failed;
  const arrivals = out[`${prefix}.arrivals`] ?? out[`${prefix}.calls`] ?? 0;
  out[`${prefix}.rejected_ratio`] = arrivals ? rejected / arrivals : 0;
  out[`${prefix}.failed_ratio`] = arrivals ? failed / arrivals : 0;
  out[`${prefix}.error_ratio`] = arrivals ? (rejected + failed) / arrivals : 0;
  for (const [name, buckets] of Object.entries(series.hists)) {
    const merged = new Uint32Array(HIST_BINS);
    let count = 0;
    for (let b = b0; b < b1; b++) {
      const h = buckets[b];
      if (!h) continue;
      for (let i = 0; i < HIST_BINS; i++) {
        const v = h[i] ?? 0;
        merged[i] = (merged[i] ?? 0) + v;
        count += v;
      }
    }
    out[`${prefix}.${name}.count`] = count;
    out[`${prefix}.${name}.mean`] = count ? (out[`${prefix}.${name}_sum`] ?? 0) / count : 0;
    for (const [label, q] of [
      ["p50", 0.5],
      ["p90", 0.9],
      ["p95", 0.95],
      ["p99", 0.99],
    ] as const) {
      out[`${prefix}.${name}.${label}`] = quantile(merged, count, q);
    }
  }
  for (const [name, g] of Object.entries(series.gauges)) {
    let sum = 0;
    let n = 0;
    let max = -Infinity;
    let min = Infinity;
    for (let b = b0; b < b1; b++) {
      const bn = g.n[b] ?? 0;
      if (!bn) continue;
      sum += g.sum[b] ?? 0;
      n += bn;
      max = Math.max(max, g.max[b] ?? -Infinity);
      min = Math.min(min, (g.sum[b] ?? 0) / bn);
    }
    out[`${prefix}.${name}.mean`] = n ? sum / n : 0;
    out[`${prefix}.${name}.max`] = n ? max : 0;
    out[`${prefix}.${name}.min`] = n ? min : 0;
  }
}

export function summarize(result: SimResult, b0 = 0, b1 = result.buckets): Metrics {
  const out: Metrics = {};
  let cost = 0;
  for (const [id, series] of Object.entries(result.nodes)) {
    summarizeSeries(id, series, b0, b1, out);
    cost += out[`${id}.cost`] ?? 0;
  }
  for (const [id, series] of Object.entries(result.edges)) summarizeSeries(id, series, b0, b1, out);
  out["total.cost"] = cost;
  return out;
}

export function metricValue(result: SimResult, metrics: Metrics, metric: string): number {
  const value = metrics[metric];
  if (value !== undefined) return value;
  const prefixes = [...Object.keys(result.nodes), ...Object.keys(result.edges), "total"];
  if (prefixes.some((prefix) => metric.startsWith(`${prefix}.`))) return 0;
  throw new Error(`unknown metric "${metric}": it must start with a node id, an edge id like "a->b", or "total"`);
}

export interface VariantRun {
  variant: string;
  params: Record<string, Scalar>;
  model: Model;
  result: SimResult;
  warnings: Issue[];
  errors: Issue[];
}

export function runVariant(raw: RawModel, variant: string, overrides: Record<string, Scalar> = {}, options: SimOptions = {}): VariantRun {
  const params = paramValues(raw, variant, overrides);
  const model = buildModel(raw, params);
  const { errors, warnings } = lint(raw, model);
  return { variant, params, model, result: simulate(model, options), warnings, errors };
}

export interface CheckOutcome {
  label: string;
  metric: string;
  op: Check["op"];
  threshold: number;
  variant: string;
  value: number;
  pass: boolean;
  from: string | null;
  to: string | null;
}

function compare(value: number, op: Check["op"], threshold: number): boolean {
  switch (op) {
    case "<":
      return value < threshold;
    case "<=":
      return value <= threshold;
    case ">":
      return value > threshold;
    case ">=":
      return value >= threshold;
    default:
      return Math.abs(value - threshold) < 1e-9;
  }
}

export function evaluateChecks(raw: RawModel, run: VariantRun): CheckOutcome[] {
  return raw.checks
    .filter((check) => check.variants === null || check.variants.includes(run.variant))
    .map((check) => {
      const [b0, b1] = bucketRange(run.result, check.from, check.to);
      const value = metricValue(run.result, summarize(run.result, b0, b1), check.metric);
      return {
        label: check.label,
        metric: check.metric,
        op: check.op,
        threshold: check.value,
        variant: run.variant,
        value,
        pass: compare(value, check.op, check.value),
        from: check.from,
        to: check.to,
      };
    });
}

export interface FitRow {
  metric: string;
  variant: string;
  observed: number;
  simulated: number;
  rel_error: number;
  note: string;
}

export function fitReport(raw: RawModel, runs: Record<string, VariantRun>): { rows: FitRow[]; score: number } {
  const rows: FitRow[] = [];
  let score = 0;
  for (const obs of raw.observed) {
    const run = runs[obs.variant];
    if (!run) continue;
    const [b0, b1] = bucketRange(run.result, obs.from, obs.to);
    const simulated = metricValue(run.result, summarize(run.result, b0, b1), obs.metric);
    const rel = (simulated - obs.value) / Math.max(Math.abs(obs.value), 1e-9);
    score += obs.weight * rel * rel;
    rows.push({ metric: obs.metric, variant: obs.variant, observed: obs.value, simulated, rel_error: rel, note: obs.note });
  }
  return { rows, score };
}

export const HEADLINE = [
  "arrivals",
  "completed",
  "rejected",
  "failed",
  "error_ratio",
  "latency.p50",
  "latency.p90",
  "latency.p99",
  "wait.p95",
  "queue.max",
  "utilization.mean",
  "limit.mean",
  "pods.max",
  "lag.max",
  "delivered",
  "lost",
  "dlq",
  "expired",
  "freshness.p50",
  "freshness.p95",
  "publish_lost",
  "retries",
  "cost",
];

export function headline(result: SimResult, metrics: Metrics): Record<string, Record<string, number>> {
  const out: Record<string, Record<string, number>> = {};
  for (const id of [...Object.keys(result.nodes), ...Object.keys(result.edges)]) {
    const row: Record<string, number> = {};
    for (const [key, value] of Object.entries(metrics)) {
      if (!key.startsWith(`${id}.`)) continue;
      const name = key.slice(id.length + 1);
      const keep = HEADLINE.includes(name) || name.startsWith("rejected.") || name.startsWith("failed.") || name.startsWith("lost.");
      if (keep && value !== 0) row[name] = Number(value.toPrecision(4));
    }
    if (Object.keys(row).length) out[id] = row;
  }
  return out;
}
