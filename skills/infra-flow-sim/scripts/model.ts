import { evalExpr, ExprError, type Scalar } from "./expr.ts";

export type { Scalar };

export interface ParamSpec {
  value: Scalar;
  range?: [number, number];
  step?: number;
  options?: Scalar[];
  unit?: string;
  label?: string;
  group?: string;
  source?: string;
  calibrate?: boolean;
}

export type Dist =
  | { dist: "const"; value: number }
  | { dist: "exp"; mean: number }
  | { dist: "lognormal"; p50: number; p95: number }
  | { dist: "uniform"; min: number; max: number };

export interface Adaptive {
  start: number;
  min: number;
  max: number;
  target_latency_s: number;
  decrease: number;
}

export interface Autoscale {
  min: number;
  max: number;
  target_utilization: number;
  interval_s: number;
  up_lag_s: number;
  down_after_s: number;
}

export interface OpMix {
  name: string;
  weight: number;
  keys: number;
  records: number;
}

export interface Burst {
  at: number;
  duration_s: number;
  multiplier: number;
}

export interface Step {
  at: number;
  rate: number;
}

interface NodeBase {
  id: string;
  label: string;
  kind: string;
  enabled: boolean;
  cost_per_pod_hour: number;
}

export interface SourceNode extends NodeBase {
  type: "source";
  rate: number;
  hourly: number[] | null;
  steps: Step[];
  bursts: Burst[];
  ops: OpMix[];
}

export interface ServiceNode extends NodeBase {
  type: "service";
  pods: number;
  concurrency: number | Adaptive;
  queue_cap: number | "limit";
  overflow_reason: string;
  service_time: Dist;
  per_record_s: number;
  ops: Record<string, Dist>;
  queue_timeout_s: number | null;
  rate_limit: { rps: number; burst: number } | null;
  key_limit: { max_distinct: number; reason: string } | null;
  error_rate: number;
  retry_after_s: number | null;
  autoscale: Autoscale | null;
  lb: "round_robin" | "random" | "least";
}

export interface StreamNode extends NodeBase {
  type: "stream";
  partitions: number;
  retention_s: number;
}

export interface FailurePolicy {
  policy: "commit" | "retry" | "block";
  attempts: number;
  backoff_s: number;
  max_backoff_s: number;
  then: "commit" | "dlq";
}

export interface ConsumerNode extends NodeBase {
  type: "consumer";
  pods: number;
  max_records: number;
  max_wait_s: number;
  service_time: Dist;
  per_record_s: number;
  on_failure: FailurePolicy;
}

export type ModelNode = SourceNode | ServiceNode | StreamNode | ConsumerNode;

export interface RetryPolicy {
  attempts: number;
  backoff_s: number;
  max_backoff_s: number;
  jitter: boolean;
  on: string[] | null;
  honor_retry_after: boolean;
}

export interface CircuitBreaker {
  failure_ratio: number;
  min_calls: number;
  window_s: number;
  open_s: number;
}

export interface Edge {
  id: string;
  from: string;
  to: string;
  mode: "call" | "async" | "publish" | "subscribe";
  label: string;
  p: number;
  timeout_s: number | null;
  retry: RetryPolicy | null;
  error_rate: number;
  pool_size: number | null;
  ops: string[] | null;
  circuit_breaker: CircuitBreaker | null;
}

export interface Fault {
  node: string;
  type: "outage" | "slowdown";
  from: number;
  to: number;
  factor: number;
}

export interface Check {
  metric: string;
  op: "<" | "<=" | ">" | ">=" | "==";
  value: number;
  from: string | null;
  to: string | null;
  variants: string[] | null;
  label: string;
}

export interface Observed {
  metric: string;
  value: number;
  from: string | null;
  to: string | null;
  variant: string;
  weight: number;
  note: string;
}

export interface Guardrail {
  expr: string;
  message: string;
  level: "error" | "warning";
}

export interface Variant {
  description: string;
  params: Record<string, Scalar>;
}

export interface Window {
  start_ms: number;
  hours: number;
  seed: number;
  bucket_s: number;
}

export interface RawModel {
  name: string;
  description: string;
  window: Window;
  params: Record<string, ParamSpec>;
  variants: Record<string, Variant>;
  checks: Check[];
  observed: Observed[];
  guardrails: Guardrail[];
  nodes: unknown[];
  edges: unknown[];
  faults: unknown[];
}

export interface Model {
  name: string;
  window: Window;
  params: Record<string, Scalar>;
  nodes: ModelNode[];
  edges: Edge[];
  faults: Fault[];
}

export interface Issue {
  path: string;
  message: string;
}

export class ModelError extends Error {
  constructor(readonly issues: Issue[]) {
    super(issues.map((issue) => `${issue.path}: ${issue.message}`).join("\n"));
  }
}

type Obj = Record<string, unknown>;

const ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
const KINDS = ["service", "datastore", "cache", "gateway", "worker", "queue", "stream", "source", "consumer", "external"];

function isObj(value: unknown): value is Obj {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

class Reader {
  readonly issues: Issue[] = [];

  fail(path: string, message: string): void {
    this.issues.push({ path, message });
  }

  keys(obj: Obj, path: string, allowed: string[]): void {
    for (const key of Object.keys(obj)) {
      if (!allowed.includes(key)) this.fail(`${path}.${key}`, "unknown key");
    }
  }

  obj(value: unknown, path: string): Obj {
    if (isObj(value)) return value;
    this.fail(path, "must be an object");
    return {};
  }

  arr(value: unknown, path: string): unknown[] {
    if (value === undefined) return [];
    if (Array.isArray(value)) return value;
    this.fail(path, "must be an array");
    return [];
  }

  num(value: unknown, path: string, fallback?: number, min = -Infinity, max = Infinity): number {
    if (value === undefined && fallback !== undefined) return fallback;
    if (typeof value !== "number" || !Number.isFinite(value)) {
      this.fail(path, value === undefined ? "is required" : "must be a finite number");
      return fallback ?? 0;
    }
    if (value < min || value > max) this.fail(path, `must be between ${min} and ${max}`);
    return value;
  }

  optNum(value: unknown, path: string, min = -Infinity): number | null {
    return value === undefined || value === null ? null : this.num(value, path, undefined, min);
  }

  str(value: unknown, path: string, fallback?: string): string {
    if (value === undefined && fallback !== undefined) return fallback;
    if (typeof value !== "string" || value.length === 0) {
      this.fail(path, value === undefined ? "is required" : "must be a non-empty string");
      return fallback ?? "";
    }
    return value;
  }

  bool(value: unknown, path: string, fallback: boolean): boolean {
    if (value === undefined) return fallback;
    if (typeof value !== "boolean") {
      this.fail(path, "must be true or false");
      return fallback;
    }
    return value;
  }

  oneOf<T extends string>(value: unknown, path: string, options: readonly T[], fallback?: T): T {
    if (value === undefined && fallback !== undefined) return fallback;
    if (typeof value === "string" && (options as readonly string[]).includes(value)) return value as T;
    this.fail(path, `must be one of ${options.join(", ")}`);
    return fallback ?? (options[0] as T);
  }

  strings(value: unknown, path: string): string[] | null {
    if (value === undefined || value === null) return null;
    if (Array.isArray(value) && value.every((item) => typeof item === "string")) return value as string[];
    this.fail(path, "must be an array of strings");
    return null;
  }
}

export function parseTime(value: unknown, window: Window, path: string, reader: Reader): number {
  if (typeof value === "number") return value;
  if (typeof value === "string") {
    const hhmm = /^(\d{1,2}):(\d{2})$/.exec(value);
    if (hhmm) {
      const start = new Date(window.start_ms);
      const target = Date.UTC(
        start.getUTCFullYear(),
        start.getUTCMonth(),
        start.getUTCDate(),
        Number(hhmm[1]),
        Number(hhmm[2]),
      );
      const ms = target < window.start_ms ? target + 86_400_000 : target;
      return (ms - window.start_ms) / 1000;
    }
    const iso = Date.parse(value);
    if (!Number.isNaN(iso)) return (iso - window.start_ms) / 1000;
  }
  reader.fail(path, 'must be seconds from the window start, "HH:MM" (UTC) or an ISO time');
  return 0;
}

function readWindow(reader: Reader, value: unknown): Window {
  const obj = reader.obj(value, "window");
  reader.keys(obj, "window", ["start", "hours", "seed", "bucket_minutes"]);
  const startText = reader.str(obj.start, "window.start", "2026-01-01T00:00:00Z");
  let start = Date.parse(startText);
  if (Number.isNaN(start)) {
    reader.fail("window.start", "must be an ISO time");
    start = 0;
  }
  return {
    start_ms: start,
    hours: reader.num(obj.hours, "window.hours", 24, 0.01, 24 * 14),
    seed: reader.num(obj.seed, "window.seed", 1),
    bucket_s: reader.num(obj.bucket_minutes, "window.bucket_minutes", 15, 0.1, 1440) * 60,
  };
}

function readParam(reader: Reader, name: string, value: unknown): ParamSpec {
  const path = `params.${name}`;
  if (typeof value === "number" || typeof value === "boolean" || typeof value === "string") return { value };
  const obj = reader.obj(value, path);
  reader.keys(obj, path, ["value", "range", "step", "options", "unit", "label", "group", "source", "calibrate"]);
  const raw = obj.value;
  if (typeof raw !== "number" && typeof raw !== "boolean" && typeof raw !== "string") {
    reader.fail(`${path}.value`, "must be a number, boolean or string");
  }
  const spec: ParamSpec = { value: typeof raw === "number" || typeof raw === "boolean" || typeof raw === "string" ? raw : 0 };
  if (obj.range !== undefined) {
    const range = obj.range;
    const [lo, hi] = Array.isArray(range) ? range : [];
    if (Array.isArray(range) && range.length === 2 && typeof lo === "number" && typeof hi === "number" && lo < hi) {
      spec.range = [lo, hi];
    } else {
      reader.fail(`${path}.range`, "must be [min, max] with min < max");
    }
  }
  if (obj.step !== undefined) spec.step = reader.num(obj.step, `${path}.step`, undefined, 0);
  if (obj.options !== undefined) {
    const options = reader.arr(obj.options, `${path}.options`);
    spec.options = options.filter(
      (item): item is Scalar => typeof item === "number" || typeof item === "string" || typeof item === "boolean",
    );
    if (!spec.options.includes(spec.value)) reader.fail(`${path}.options`, "must include the value");
  }
  for (const key of ["unit", "label", "group", "source"] as const) {
    if (obj[key] !== undefined) spec[key] = reader.str(obj[key], `${path}.${key}`);
  }
  if (obj.calibrate !== undefined) spec.calibrate = reader.bool(obj.calibrate, `${path}.calibrate`, false);
  if (spec.calibrate && !spec.range) reader.fail(`${path}.calibrate`, "needs a range");
  return spec;
}

function readCheck(reader: Reader, value: unknown, path: string): Check {
  const obj = reader.obj(value, path);
  reader.keys(obj, path, ["metric", "op", "value", "from", "to", "variants", "label"]);
  const metric = reader.str(obj.metric, `${path}.metric`);
  const op = reader.oneOf(obj.op, `${path}.op`, ["<", "<=", ">", ">=", "=="] as const);
  const threshold = reader.num(obj.value, `${path}.value`);
  return {
    metric,
    op,
    value: threshold,
    from: obj.from === undefined ? null : reader.str(obj.from, `${path}.from`),
    to: obj.to === undefined ? null : reader.str(obj.to, `${path}.to`),
    variants: reader.strings(obj.variants, `${path}.variants`),
    label: obj.label === undefined ? `${metric} ${op} ${threshold}` : reader.str(obj.label, `${path}.label`),
  };
}

function readObserved(reader: Reader, value: unknown, path: string): Observed {
  const obj = reader.obj(value, path);
  reader.keys(obj, path, ["metric", "value", "from", "to", "variant", "weight", "note"]);
  return {
    metric: reader.str(obj.metric, `${path}.metric`),
    value: reader.num(obj.value, `${path}.value`),
    from: obj.from === undefined ? null : reader.str(obj.from, `${path}.from`),
    to: obj.to === undefined ? null : reader.str(obj.to, `${path}.to`),
    variant: reader.str(obj.variant, `${path}.variant`, "baseline"),
    weight: reader.num(obj.weight, `${path}.weight`, 1, 0),
    note: obj.note === undefined ? "" : reader.str(obj.note, `${path}.note`),
  };
}

export function parseRawModel(input: unknown): RawModel {
  const reader = new Reader();
  const obj = reader.obj(input, "model");
  reader.keys(obj, "model", [
    "name",
    "description",
    "window",
    "params",
    "variants",
    "nodes",
    "edges",
    "faults",
    "checks",
    "observed",
    "guardrails",
  ]);
  const params: Record<string, ParamSpec> = {};
  const paramObj = obj.params === undefined ? {} : reader.obj(obj.params, "params");
  for (const [name, value] of Object.entries(paramObj)) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) reader.fail(`params.${name}`, "name must be an identifier");
    params[name] = readParam(reader, name, value);
  }
  const variants: Record<string, Variant> = {};
  const variantObj = obj.variants === undefined ? {} : reader.obj(obj.variants, "variants");
  for (const [name, value] of Object.entries(variantObj)) {
    const path = `variants.${name}`;
    if (name === "baseline") reader.fail(path, '"baseline" is reserved for the model\'s own parameter values');
    const v = reader.obj(value, path);
    reader.keys(v, path, ["description", "params"]);
    const overrides: Record<string, Scalar> = {};
    for (const [key, raw] of Object.entries(v.params === undefined ? {} : reader.obj(v.params, `${path}.params`))) {
      if (!(key in params)) reader.fail(`${path}.params.${key}`, "unknown parameter");
      if (typeof raw === "number" || typeof raw === "boolean" || typeof raw === "string") overrides[key] = raw;
      else reader.fail(`${path}.params.${key}`, "must be a number, boolean or string");
    }
    variants[name] = { description: v.description === undefined ? "" : reader.str(v.description, `${path}.description`), params: overrides };
  }
  const guardrails = reader.arr(obj.guardrails, "guardrails").map((value, index): Guardrail => {
    const path = `guardrails[${index}]`;
    const g = reader.obj(value, path);
    reader.keys(g, path, ["expr", "message", "level"]);
    return {
      expr: reader.str(g.expr, `${path}.expr`),
      message: reader.str(g.message, `${path}.message`),
      level: reader.oneOf(g.level, `${path}.level`, ["error", "warning"] as const, "warning"),
    };
  });
  const model: RawModel = {
    name: reader.str(obj.name, "name"),
    description: obj.description === undefined ? "" : reader.str(obj.description, "description"),
    window: readWindow(reader, obj.window ?? {}),
    params,
    variants,
    checks: reader.arr(obj.checks, "checks").map((value, index) => readCheck(reader, value, `checks[${index}]`)),
    observed: reader.arr(obj.observed, "observed").map((value, index) => readObserved(reader, value, `observed[${index}]`)),
    guardrails,
    nodes: reader.arr(obj.nodes, "nodes"),
    edges: reader.arr(obj.edges, "edges"),
    faults: reader.arr(obj.faults, "faults"),
  };
  for (const check of model.checks) {
    for (const variant of check.variants ?? []) {
      if (variant !== "baseline" && !(variant in variants)) reader.fail("checks", `unknown variant "${variant}"`);
    }
  }
  for (const observed of model.observed) {
    if (observed.variant !== "baseline" && !(observed.variant in variants)) {
      reader.fail("observed", `unknown variant "${observed.variant}"`);
    }
  }
  if (reader.issues.length) throw new ModelError(reader.issues);
  return model;
}

export function paramValues(raw: RawModel, variant: string, overrides: Record<string, Scalar> = {}): Record<string, Scalar> {
  const values: Record<string, Scalar> = {};
  for (const [name, spec] of Object.entries(raw.params)) values[name] = spec.value;
  if (variant !== "baseline") {
    const found = raw.variants[variant];
    if (!found) throw new ModelError([{ path: "variant", message: `unknown variant "${variant}"` }]);
    Object.assign(values, found.params);
  }
  for (const [name, value] of Object.entries(overrides)) {
    if (!(name in raw.params)) throw new ModelError([{ path: `set.${name}`, message: "unknown parameter" }]);
    values[name] = value;
  }
  return values;
}

function resolveRefs(value: unknown, env: Record<string, Scalar>, path: string, reader: Reader): unknown {
  if (typeof value === "string") {
    if (value.startsWith("$")) {
      const name = value.slice(1);
      if (!(name in env)) {
        reader.fail(path, `unknown parameter "${name}"`);
        return value;
      }
      return env[name];
    }
    if (value.startsWith("=")) {
      try {
        return evalExpr(value.slice(1), env);
      } catch (error) {
        reader.fail(path, error instanceof ExprError ? error.message : String(error));
        return value;
      }
    }
    return value;
  }
  if (Array.isArray(value)) return value.map((item, index) => resolveRefs(item, env, `${path}[${index}]`, reader));
  if (isObj(value)) {
    const out: Obj = {};
    for (const [key, item] of Object.entries(value)) out[key] = resolveRefs(item, env, `${path}.${key}`, reader);
    return out;
  }
  return value;
}

function readDist(reader: Reader, value: unknown, path: string): Dist {
  if (value === undefined) return { dist: "const", value: 0 };
  if (typeof value === "number") return { dist: "const", value: reader.num(value, path, 0, 0) };
  const obj = reader.obj(value, path);
  const kind = reader.oneOf(obj.dist, `${path}.dist`, ["const", "exp", "lognormal", "uniform"] as const);
  switch (kind) {
    case "const":
      reader.keys(obj, path, ["dist", "value"]);
      return { dist: kind, value: reader.num(obj.value, `${path}.value`, undefined, 0) };
    case "exp":
      reader.keys(obj, path, ["dist", "mean"]);
      return { dist: kind, mean: reader.num(obj.mean, `${path}.mean`, undefined, 0) };
    case "lognormal": {
      reader.keys(obj, path, ["dist", "p50", "p95"]);
      const p50 = reader.num(obj.p50, `${path}.p50`, undefined, 1e-9);
      const p95 = reader.num(obj.p95, `${path}.p95`, undefined, 1e-9);
      if (p95 < p50) reader.fail(path, "p95 must be at least p50");
      return { dist: kind, p50, p95 };
    }
    case "uniform": {
      reader.keys(obj, path, ["dist", "min", "max"]);
      const min = reader.num(obj.min, `${path}.min`, undefined, 0);
      const max = reader.num(obj.max, `${path}.max`, undefined, 0);
      if (max < min) reader.fail(path, "max must be at least min");
      return { dist: kind, min, max };
    }
  }
}

const COMMON = ["id", "type", "label", "kind", "enabled", "cost_per_pod_hour"];

function readNode(reader: Reader, value: unknown, path: string, window: Window): ModelNode | null {
  const obj = reader.obj(value, path);
  const id = reader.str(obj.id, `${path}.id`);
  if (id && !ID.test(id)) reader.fail(`${path}.id`, "must match [A-Za-z0-9][A-Za-z0-9_-]{0,63}");
  const type = reader.oneOf(obj.type, `${path}.type`, ["source", "service", "stream", "consumer"] as const);
  const base = {
    id,
    label: obj.label === undefined ? id : reader.str(obj.label, `${path}.label`),
    kind: reader.oneOf(obj.kind, `${path}.kind`, KINDS, type),
    enabled: reader.bool(obj.enabled, `${path}.enabled`, true),
    cost_per_pod_hour: reader.num(obj.cost_per_pod_hour, `${path}.cost_per_pod_hour`, 0, 0),
  };
  if (type === "source") {
    reader.keys(obj, path, [...COMMON, "rate", "hourly", "steps", "bursts", "ops"]);
    let hourly: number[] | null = null;
    if (obj.hourly !== undefined) {
      const list = reader.arr(obj.hourly, `${path}.hourly`);
      if (list.length !== 24) reader.fail(`${path}.hourly`, "must have 24 multipliers, one per UTC hour");
      hourly = list.map((item, index) => reader.num(item, `${path}.hourly[${index}]`, 0, 0));
    }
    const ops = reader.arr(obj.ops, `${path}.ops`).map((item, index): OpMix => {
      const p = `${path}.ops[${index}]`;
      const op = reader.obj(item, p);
      reader.keys(op, p, ["name", "weight", "keys", "records"]);
      return {
        name: reader.str(op.name, `${p}.name`),
        weight: reader.num(op.weight, `${p}.weight`, 1, 0),
        keys: Math.round(reader.num(op.keys, `${p}.keys`, 1, 1)),
        records: Math.round(reader.num(op.records, `${p}.records`, 1, 1)),
      };
    });
    return {
      ...base,
      type,
      rate: reader.num(obj.rate, `${path}.rate`, undefined, 0),
      hourly,
      steps: reader.arr(obj.steps, `${path}.steps`).map((item, index) => {
        const p = `${path}.steps[${index}]`;
        const step = reader.obj(item, p);
        reader.keys(step, p, ["at", "rate"]);
        return { at: parseTime(step.at, window, `${p}.at`, reader), rate: reader.num(step.rate, `${p}.rate`, undefined, 0) };
      }),
      bursts: reader.arr(obj.bursts, `${path}.bursts`).map((item, index) => {
        const p = `${path}.bursts[${index}]`;
        const burst = reader.obj(item, p);
        reader.keys(burst, p, ["at", "duration_s", "multiplier"]);
        return {
          at: parseTime(burst.at, window, `${p}.at`, reader),
          duration_s: reader.num(burst.duration_s, `${p}.duration_s`, undefined, 0),
          multiplier: reader.num(burst.multiplier, `${p}.multiplier`, undefined, 0),
        };
      }),
      ops: ops.length ? ops : [{ name: "default", weight: 1, keys: 1, records: 1 }],
    };
  }
  if (type === "service") {
    reader.keys(obj, path, [
      ...COMMON,
      "pods",
      "replicas",
      "concurrency",
      "queue_cap",
      "overflow_reason",
      "service_time",
      "per_record_s",
      "ops",
      "queue_timeout_s",
      "rate_limit",
      "key_limit",
      "error_rate",
      "retry_after_s",
      "autoscale",
      "lb",
    ]);
    const pods = Math.round(reader.num(obj.pods ?? obj.replicas, `${path}.pods`, 1, 1, 10_000));
    let concurrency: number | Adaptive;
    if (isObj(obj.concurrency)) {
      const c = obj.concurrency;
      const p = `${path}.concurrency`;
      reader.keys(c, p, ["adaptive"]);
      const a = reader.obj(c.adaptive, `${p}.adaptive`);
      reader.keys(a, `${p}.adaptive`, ["start", "min", "max", "target_latency_s", "decrease"]);
      const max = reader.num(a.max, `${p}.adaptive.max`, undefined, 1);
      const min = reader.num(a.min, `${p}.adaptive.min`, 1, 1);
      if (min > max) reader.fail(`${p}.adaptive`, "min must be at most max");
      concurrency = {
        start: reader.num(a.start, `${p}.adaptive.start`, max, 1),
        min,
        max,
        target_latency_s: reader.num(a.target_latency_s, `${p}.adaptive.target_latency_s`, undefined, 0),
        decrease: reader.num(a.decrease, `${p}.adaptive.decrease`, 0.3, 0.01, 0.99),
      };
    } else {
      concurrency = Math.round(reader.num(obj.concurrency, `${path}.concurrency`, 1, 1));
    }
    const queueCap =
      obj.queue_cap === "limit" ? "limit" : Math.round(reader.num(obj.queue_cap, `${path}.queue_cap`, 0, 0));
    const opsObj = obj.ops === undefined ? {} : reader.obj(obj.ops, `${path}.ops`);
    const ops: Record<string, Dist> = {};
    for (const [name, dist] of Object.entries(opsObj)) ops[name] = readDist(reader, dist, `${path}.ops.${name}`);
    let rateLimit: ServiceNode["rate_limit"] = null;
    if (obj.rate_limit !== undefined) {
      const r = reader.obj(obj.rate_limit, `${path}.rate_limit`);
      reader.keys(r, `${path}.rate_limit`, ["rps", "burst"]);
      const rps = reader.num(r.rps, `${path}.rate_limit.rps`, undefined, 0);
      rateLimit = { rps, burst: reader.num(r.burst, `${path}.rate_limit.burst`, Math.max(1, rps), 1) };
    }
    let keyLimit: ServiceNode["key_limit"] = null;
    if (obj.key_limit !== undefined) {
      const k = reader.obj(obj.key_limit, `${path}.key_limit`);
      reader.keys(k, `${path}.key_limit`, ["max_distinct", "reason"]);
      keyLimit = {
        max_distinct: reader.num(k.max_distinct, `${path}.key_limit.max_distinct`, undefined, 1),
        reason: reader.str(k.reason, `${path}.key_limit.reason`, "too_many_keys"),
      };
    }
    let autoscale: Autoscale | null = null;
    if (obj.autoscale !== undefined) {
      const a = reader.obj(obj.autoscale, `${path}.autoscale`);
      const p = `${path}.autoscale`;
      reader.keys(a, p, ["min", "max", "target_utilization", "interval_s", "up_lag_s", "down_after_s"]);
      autoscale = {
        min: Math.round(reader.num(a.min, `${p}.min`, pods, 1)),
        max: Math.round(reader.num(a.max, `${p}.max`, undefined, 1)),
        target_utilization: reader.num(a.target_utilization, `${p}.target_utilization`, 0.7, 0.05, 1),
        interval_s: reader.num(a.interval_s, `${p}.interval_s`, 60, 1),
        up_lag_s: reader.num(a.up_lag_s, `${p}.up_lag_s`, 120, 0),
        down_after_s: reader.num(a.down_after_s, `${p}.down_after_s`, 600, 0),
      };
      if (autoscale.max < autoscale.min) reader.fail(p, "max must be at least min");
    }
    return {
      ...base,
      type,
      pods,
      concurrency,
      queue_cap: queueCap,
      overflow_reason: reader.str(obj.overflow_reason, `${path}.overflow_reason`, "overflow"),
      service_time: readDist(reader, obj.service_time, `${path}.service_time`),
      per_record_s: reader.num(obj.per_record_s, `${path}.per_record_s`, 0, 0),
      ops,
      queue_timeout_s: reader.optNum(obj.queue_timeout_s, `${path}.queue_timeout_s`, 0),
      rate_limit: rateLimit,
      key_limit: keyLimit,
      error_rate: reader.num(obj.error_rate, `${path}.error_rate`, 0, 0, 1),
      retry_after_s: reader.optNum(obj.retry_after_s, `${path}.retry_after_s`, 0),
      autoscale,
      lb: reader.oneOf(obj.lb, `${path}.lb`, ["round_robin", "random", "least"] as const, "round_robin"),
    };
  }
  if (type === "stream") {
    reader.keys(obj, path, [...COMMON, "partitions", "retention_s"]);
    return {
      ...base,
      type,
      partitions: Math.round(reader.num(obj.partitions, `${path}.partitions`, 1, 1, 10_000)),
      retention_s: reader.num(obj.retention_s, `${path}.retention_s`, 7 * 86_400, 1),
    };
  }
  reader.keys(obj, path, [...COMMON, "pods", "max_records", "max_wait_s", "service_time", "per_record_s", "on_failure"]);
  const failure = obj.on_failure === undefined ? {} : reader.obj(obj.on_failure, `${path}.on_failure`);
  reader.keys(failure, `${path}.on_failure`, ["policy", "attempts", "backoff_s", "max_backoff_s", "then"]);
  return {
    ...base,
    type: "consumer",
    pods: Math.round(reader.num(obj.pods, `${path}.pods`, 1, 1, 10_000)),
    max_records: Math.round(reader.num(obj.max_records, `${path}.max_records`, 500, 1)),
    max_wait_s: reader.num(obj.max_wait_s, `${path}.max_wait_s`, 1, 0),
    service_time: readDist(reader, obj.service_time, `${path}.service_time`),
    per_record_s: reader.num(obj.per_record_s, `${path}.per_record_s`, 0, 0),
    on_failure: {
      policy: reader.oneOf(failure.policy, `${path}.on_failure.policy`, ["commit", "retry", "block"] as const, "retry"),
      attempts: Math.round(reader.num(failure.attempts, `${path}.on_failure.attempts`, 3, 0)),
      backoff_s: reader.num(failure.backoff_s, `${path}.on_failure.backoff_s`, 1, 0),
      max_backoff_s: reader.num(failure.max_backoff_s, `${path}.on_failure.max_backoff_s`, 60, 0),
      then: reader.oneOf(failure.then, `${path}.on_failure.then`, ["commit", "dlq"] as const, "dlq"),
    },
  };
}

function readEdge(reader: Reader, value: unknown, path: string, nodes: Map<string, ModelNode>): Edge | null {
  const obj = reader.obj(value, path);
  reader.keys(obj, path, [
    "from",
    "to",
    "mode",
    "label",
    "p",
    "timeout_s",
    "retry",
    "error_rate",
    "pool_size",
    "ops",
    "enabled",
    "circuit_breaker",
  ]);
  const from = reader.str(obj.from, `${path}.from`);
  const to = reader.str(obj.to, `${path}.to`);
  const source = nodes.get(from);
  const target = nodes.get(to);
  if (!source) reader.fail(`${path}.from`, `unknown node "${from}"`);
  if (!target) reader.fail(`${path}.to`, `unknown node "${to}"`);
  if (!reader.bool(obj.enabled, `${path}.enabled`, true)) return null;
  let mode: Edge["mode"] = reader.oneOf(obj.mode, `${path}.mode`, ["call", "async"] as const, "call");
  if (source && target) {
    if (target.type === "source") reader.fail(path, "a source cannot receive traffic");
    if (target.type === "stream") {
      if (source.type !== "source" && source.type !== "service") reader.fail(path, "only sources and services publish to a stream");
      mode = "publish";
    } else if (source.type === "stream") {
      if (target.type !== "consumer") reader.fail(path, "a stream can only feed a consumer");
      mode = "subscribe";
    } else if (target.type === "consumer") {
      reader.fail(path, "a consumer reads from a stream; connect it with an edge from the stream");
    }
  }
  let retry: RetryPolicy | null = null;
  if (obj.retry !== undefined) {
    const r = reader.obj(obj.retry, `${path}.retry`);
    reader.keys(r, `${path}.retry`, ["attempts", "backoff_s", "max_backoff_s", "jitter", "on", "honor_retry_after"]);
    retry = {
      attempts: Math.round(reader.num(r.attempts, `${path}.retry.attempts`, 0, 0, 100)),
      backoff_s: reader.num(r.backoff_s, `${path}.retry.backoff_s`, 0.1, 0),
      max_backoff_s: reader.num(r.max_backoff_s, `${path}.retry.max_backoff_s`, 10, 0),
      jitter: reader.bool(r.jitter, `${path}.retry.jitter`, true),
      on: reader.strings(r.on, `${path}.retry.on`),
      honor_retry_after: reader.bool(r.honor_retry_after, `${path}.retry.honor_retry_after`, false),
    };
  }
  let breaker: CircuitBreaker | null = null;
  if (obj.circuit_breaker !== undefined) {
    const c = reader.obj(obj.circuit_breaker, `${path}.circuit_breaker`);
    const p = `${path}.circuit_breaker`;
    reader.keys(c, p, ["failure_ratio", "min_calls", "window_s", "open_s"]);
    breaker = {
      failure_ratio: reader.num(c.failure_ratio, `${p}.failure_ratio`, 0.5, 0.01, 1),
      min_calls: reader.num(c.min_calls, `${p}.min_calls`, 20, 1),
      window_s: reader.num(c.window_s, `${p}.window_s`, 10, 0.1),
      open_s: reader.num(c.open_s, `${p}.open_s`, 30, 0.1),
    };
  }
  return {
    id: `${from}->${to}`,
    from,
    to,
    mode,
    label: obj.label === undefined ? "" : reader.str(obj.label, `${path}.label`),
    p: reader.num(obj.p, `${path}.p`, 1, 0, 1),
    timeout_s: reader.optNum(obj.timeout_s, `${path}.timeout_s`, 0),
    retry,
    error_rate: reader.num(obj.error_rate, `${path}.error_rate`, 0, 0, 1),
    pool_size: obj.pool_size === undefined ? null : Math.round(reader.num(obj.pool_size, `${path}.pool_size`, 1, 1)),
    ops: reader.strings(obj.ops, `${path}.ops`),
    circuit_breaker: breaker,
  };
}

function findCycle(nodes: ModelNode[], edges: Edge[]): string[] | null {
  const out = new Map<string, string[]>();
  for (const edge of edges) {
    if (edge.mode !== "call") continue;
    out.set(edge.from, [...(out.get(edge.from) ?? []), edge.to]);
  }
  const state = new Map<string, number>();
  const stack: string[] = [];
  const visit = (id: string): string[] | null => {
    state.set(id, 1);
    stack.push(id);
    for (const next of out.get(id) ?? []) {
      if (state.get(next) === 1) return [...stack.slice(stack.indexOf(next)), next];
      if (!state.get(next)) {
        const found = visit(next);
        if (found) return found;
      }
    }
    stack.pop();
    state.set(id, 2);
    return null;
  };
  for (const node of nodes) {
    if (!state.get(node.id)) {
      const found = visit(node.id);
      if (found) return found;
    }
  }
  return null;
}

export function buildModel(raw: RawModel, params: Record<string, Scalar>): Model {
  const reader = new Reader();
  const nodes: ModelNode[] = [];
  const byId = new Map<string, ModelNode>();
  raw.nodes.forEach((value, index) => {
    const node = readNode(reader, resolveRefs(value, params, `nodes[${index}]`, reader), `nodes[${index}]`, raw.window);
    if (!node) return;
    if (byId.has(node.id)) reader.fail(`nodes[${index}].id`, `duplicate id "${node.id}"`);
    byId.set(node.id, node);
    nodes.push(node);
  });
  const edges: Edge[] = [];
  const seen = new Set<string>();
  raw.edges.forEach((value, index) => {
    const edge = readEdge(reader, resolveRefs(value, params, `edges[${index}]`, reader), `edges[${index}]`, byId);
    if (!edge) return;
    if (seen.has(edge.id)) reader.fail(`edges[${index}]`, `duplicate edge ${edge.id}`);
    seen.add(edge.id);
    edges.push(edge);
  });
  for (const node of nodes) {
    if (node.type === "consumer") {
      const inputs = edges.filter((edge) => edge.to === node.id && edge.mode === "subscribe");
      if (inputs.length !== 1) reader.fail(`nodes.${node.id}`, "a consumer needs exactly one edge from a stream");
    }
    if (node.type === "source" && node.enabled && !edges.some((edge) => edge.from === node.id)) {
      reader.fail(`nodes.${node.id}`, "a source needs at least one outgoing edge");
    }
  }
  const cycle = findCycle(nodes, edges);
  if (cycle) reader.fail("edges", `synchronous calls form a cycle: ${cycle.join(" -> ")}`);
  const faults = raw.faults.map((value, index): Fault => {
    const path = `faults[${index}]`;
    const obj = reader.obj(resolveRefs(value, params, path, reader), path);
    reader.keys(obj, path, ["node", "type", "from", "to", "factor"]);
    const node = reader.str(obj.node, `${path}.node`);
    if (!byId.has(node)) reader.fail(`${path}.node`, `unknown node "${node}"`);
    return {
      node,
      type: reader.oneOf(obj.type, `${path}.type`, ["outage", "slowdown"] as const),
      from: parseTime(obj.from, raw.window, `${path}.from`, reader),
      to: parseTime(obj.to, raw.window, `${path}.to`, reader),
      factor: reader.num(obj.factor, `${path}.factor`, 1, 0),
    };
  });
  if (reader.issues.length) throw new ModelError(reader.issues);
  return { name: raw.name, window: raw.window, params, nodes, edges, faults };
}

function envName(id: string): string {
  return id.replace(/-/g, "_");
}

export function guardrailEnv(model: Model): Record<string, Scalar> {
  const env: Record<string, Scalar> = { ...model.params };
  for (const node of model.nodes) {
    const prefix = envName(node.id);
    if (node.type === "service") {
      env[`${prefix}.pods`] = node.pods;
      env[`${prefix}.queue_cap`] = node.queue_cap === "limit" ? -1 : node.queue_cap;
      if (typeof node.concurrency === "number") {
        env[`${prefix}.concurrency`] = node.concurrency;
        env[`${prefix}.concurrency_min`] = node.concurrency;
        env[`${prefix}.concurrency_max`] = node.concurrency;
      } else {
        env[`${prefix}.concurrency`] = node.concurrency.max;
        env[`${prefix}.concurrency_min`] = node.concurrency.min;
        env[`${prefix}.concurrency_max`] = node.concurrency.max;
        env[`${prefix}.target_latency_s`] = node.concurrency.target_latency_s;
      }
      if (node.autoscale) env[`${prefix}.pods_max`] = node.autoscale.max;
    } else if (node.type === "consumer") {
      env[`${prefix}.pods`] = node.pods;
      env[`${prefix}.max_records`] = node.max_records;
    } else if (node.type === "stream") {
      env[`${prefix}.partitions`] = node.partitions;
    } else {
      env[`${prefix}.rate`] = node.rate;
    }
  }
  for (const edge of model.edges) {
    const prefix = `${envName(edge.from)}__${envName(edge.to)}`;
    env[`${prefix}.timeout_s`] = edge.timeout_s ?? -1;
    env[`${prefix}.pool_size`] = edge.pool_size ?? -1;
    env[`${prefix}.retry_attempts`] = edge.retry?.attempts ?? 0;
  }
  return env;
}

export function lint(raw: RawModel, model: Model): { errors: Issue[]; warnings: Issue[] } {
  const errors: Issue[] = [];
  const warnings: Issue[] = [];
  const byId = new Map(model.nodes.map((node) => [node.id, node]));
  for (const edge of model.edges) {
    const target = byId.get(edge.to);
    const source = byId.get(edge.from);
    if (target?.type === "service" && typeof target.concurrency !== "number" && edge.timeout_s !== null) {
      if (target.concurrency.target_latency_s >= edge.timeout_s) {
        warnings.push({
          path: `edges.${edge.id}`,
          message: `${edge.to} target_latency_s (${target.concurrency.target_latency_s}s) is at or above this edge's timeout (${edge.timeout_s}s): the limiter never sheds before callers time out, so overload shows up as timeouts`,
        });
      }
    }
    if (edge.retry && edge.retry.attempts > 0 && !edge.retry.jitter) {
      warnings.push({ path: `edges.${edge.id}.retry`, message: "retries without jitter synchronise into retry storms" });
    }
    if (edge.pool_size !== null && source?.type === "service") {
      const callerMax = typeof source.concurrency === "number" ? source.concurrency : source.concurrency.max;
      if (edge.pool_size < callerMax) {
        warnings.push({
          path: `edges.${edge.id}.pool_size`,
          message: `pool_size ${edge.pool_size} is below ${edge.from}'s per-pod concurrency ${callerMax}: requests wait for a connection`,
        });
      }
    }
  }
  for (const node of model.nodes) {
    if (node.type === "consumer") {
      const input = model.edges.find((edge) => edge.to === node.id && edge.mode === "subscribe");
      const stream = input ? byId.get(input.from) : undefined;
      if (stream?.type === "stream" && node.pods > stream.partitions) {
        warnings.push({
          path: `nodes.${node.id}.pods`,
          message: `${node.pods} pods for ${stream.partitions} partitions: ${node.pods - stream.partitions} pods stay idle`,
        });
      }
      if (node.on_failure.policy === "commit") {
        warnings.push({
          path: `nodes.${node.id}.on_failure`,
          message: "policy commit drops every record of a failed batch",
        });
      }
    }
    if (node.type !== "source" && !model.edges.some((edge) => edge.to === node.id)) {
      warnings.push({ path: `nodes.${node.id}`, message: "nothing sends traffic to this node" });
    }
  }
  const env = guardrailEnv(model);
  raw.guardrails.forEach((guardrail, index) => {
    try {
      if (!evalExpr(guardrail.expr, env)) {
        (guardrail.level === "error" ? errors : warnings).push({
          path: `guardrails[${index}]`,
          message: `${guardrail.message} (${guardrail.expr})`,
        });
      }
    } catch (error) {
      errors.push({ path: `guardrails[${index}]`, message: error instanceof Error ? error.message : String(error) });
    }
  });
  return { errors, warnings };
}
