import type {
  Adaptive,
  ConsumerNode,
  Dist,
  Edge,
  Fault,
  Model,
  ServiceNode,
  SourceNode,
  StreamNode,
} from "./model.ts";

export const HIST_LOW = 1e-4;
export const HIST_PER_DECADE = 20;
export const HIST_BINS = HIST_PER_DECADE * 8 + 2;

export function histBin(value: number): number {
  if (value <= HIST_LOW) return 0;
  return Math.min(HIST_BINS - 1, Math.floor(Math.log10(value / HIST_LOW) * HIST_PER_DECADE) + 1);
}

export function histValue(bin: number): number {
  if (bin <= 0) return HIST_LOW;
  return HIST_LOW * 10 ** ((bin - 0.5) / HIST_PER_DECADE);
}

export interface Gauge {
  sum: Float64Array;
  n: Float64Array;
  max: Float64Array;
}

export interface Series {
  counters: Record<string, Float64Array>;
  hists: Record<string, Uint32Array[]>;
  gauges: Record<string, Gauge>;
}

export interface SimResult {
  name: string;
  params: Record<string, number | boolean | string>;
  start_ms: number;
  hours: number;
  bucket_s: number;
  buckets: number;
  nodes: Record<string, Series>;
  edges: Record<string, Series>;
  events: number;
  truncated: boolean;
  wall_ms: number;
}

export interface SimOptions {
  maxEvents?: number;
}

class Recorder {
  readonly series: Series = { counters: {}, hists: {}, gauges: {} };
  private readonly sumKeys = new Map<string, string>();
  constructor(private readonly buckets: number) {}

  count(name: string, bucket: number, value = 1): void {
    let arr = this.series.counters[name];
    if (!arr) {
      arr = new Float64Array(this.buckets);
      this.series.counters[name] = arr;
    }
    arr[bucket] = (arr[bucket] ?? 0) + value;
  }

  hist(name: string, bucket: number, value: number): void {
    let arr = this.series.hists[name];
    if (!arr) {
      arr = Array.from({ length: this.buckets }, () => new Uint32Array(HIST_BINS));
      this.series.hists[name] = arr;
    }
    const h = arr[bucket];
    if (h) {
      const bin = histBin(value);
      h[bin] = (h[bin] ?? 0) + 1;
    }
    let sumKey = this.sumKeys.get(name);
    if (!sumKey) {
      sumKey = `${name}_sum`;
      this.sumKeys.set(name, sumKey);
    }
    this.count(sumKey, bucket, value);
  }

  gauge(name: string, bucket: number, value: number): void {
    let g = this.series.gauges[name];
    if (!g) {
      g = {
        sum: new Float64Array(this.buckets),
        n: new Float64Array(this.buckets),
        max: new Float64Array(this.buckets).fill(-Infinity),
      };
      this.series.gauges[name] = g;
    }
    g.sum[bucket] = (g.sum[bucket] ?? 0) + value;
    g.n[bucket] = (g.n[bucket] ?? 0) + 1;
    if (value > (g.max[bucket] ?? -Infinity)) g.max[bucket] = value;
  }
}

class Rng {
  private state: number;
  constructor(seed: number) {
    this.state = (Math.floor(seed) ^ 0x9e3779b9) >>> 0;
  }

  next(): number {
    this.state = (this.state + 0x6d2b79f5) >>> 0;
    let t = this.state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  normal(): number {
    const u = Math.max(this.next(), 1e-12);
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * this.next());
  }

  sample(dist: Dist): number {
    switch (dist.dist) {
      case "const":
        return dist.value;
      case "exp":
        return -Math.log(1 - this.next()) * dist.mean;
      case "uniform":
        return dist.min + (dist.max - dist.min) * this.next();
      case "lognormal": {
        const mu = Math.log(dist.p50);
        const sigma = (Math.log(dist.p95) - mu) / 1.6448536;
        return Math.exp(mu + sigma * this.normal());
      }
    }
  }
}

interface Ev {
  t: number;
  seq: number;
  fn: () => void;
}

class Heap {
  private items: Ev[] = [];

  get size(): number {
    return this.items.length;
  }

  push(ev: Ev): void {
    const items = this.items;
    items.push(ev);
    let i = items.length - 1;
    while (i > 0) {
      const parent = (i - 1) >> 1;
      const p = items[parent] as Ev;
      if (p.t < ev.t || (p.t === ev.t && p.seq < ev.seq)) break;
      items[i] = p;
      i = parent;
    }
    items[i] = ev;
  }

  pop(): Ev | undefined {
    const items = this.items;
    const top = items[0];
    const last = items.pop();
    if (!top || !last || items.length === 0) return top;
    let i = 0;
    const n = items.length;
    for (;;) {
      const l = 2 * i + 1;
      if (l >= n) break;
      const r = l + 1;
      const left = items[l] as Ev;
      const right = items[r];
      const child = right && (right.t < left.t || (right.t === left.t && right.seq < left.seq)) ? r : l;
      const c = items[child] as Ev;
      if (last.t < c.t || (last.t === c.t && last.seq < c.seq)) break;
      items[i] = c;
      i = child;
    }
    items[i] = last;
    return top;
  }
}

class Deque<T> {
  private items: T[] = [];
  private head = 0;

  get length(): number {
    return this.items.length - this.head;
  }

  push(item: T): void {
    this.items.push(item);
  }

  peek(): T | undefined {
    return this.items[this.head];
  }

  shift(): T | undefined {
    if (this.head >= this.items.length) return undefined;
    const item = this.items[this.head];
    this.head++;
    if (this.head > 1024 && this.head * 2 > this.items.length) {
      this.items = this.items.slice(this.head);
      this.head = 0;
    }
    return item;
  }
}

interface Req {
  op: string;
  key: number;
  records: number;
  keys: number[] | null;
  times: number[] | null;
  born: number;
}

type Result = { ok: true } | { ok: false; reason: string; retryAfter: number | null };
type Done = (result: Result) => void;

const OK: Result = { ok: true };

interface Item {
  req: Req;
  done: Done;
  enq: number;
}

interface Pod {
  idx: number;
  inflight: number;
  queue: Deque<Item>;
  limit: number;
  active: boolean;
}

interface Pool {
  used: number;
  waiters: Deque<() => void>;
}

interface EdgeRt {
  edge: Edge;
  rec: Recorder;
  pools: Map<string, Pool>;
  windowStart: number;
  calls: number;
  fails: number;
  openUntil: number;
}

interface ServiceRt {
  node: ServiceNode;
  rec: Recorder;
  pods: Pod[];
  active: Pod[] | null;
  rr: number;
  tokens: number;
  tokenT: number;
  pendingAdds: number;
  belowSince: number | null;
  utilSum: number;
  utilN: number;
  out: EdgeRt[];
}

interface Msg {
  req: Req;
  t: number;
}

interface ConsumerPod {
  idx: number;
  busy: boolean;
  wakeAt: number | null;
  pending: number;
  parts: number[];
  cursor: number;
}

interface ConsumerRt {
  node: ConsumerNode;
  rec: Recorder;
  parts: Deque<Msg>[];
  pods: ConsumerPod[];
  owner: ConsumerPod[];
  out: EdgeRt[];
  retention_s: number;
}

interface StreamRt {
  node: StreamNode;
  rec: Recorder;
  groups: ConsumerRt[];
}

interface SourceRt {
  index: number;
  node: SourceNode;
  rec: Recorder;
  out: EdgeRt[];
  weights: number[];
  total: number;
  lambdaMax: number;
}

export function simulate(model: Model, options: SimOptions = {}): SimResult {
  const wallStart = performance.now();
  const { window } = model;
  const end = window.hours * 3600;
  const buckets = Math.max(1, Math.ceil(end / window.bucket_s));
  const maxEvents = options.maxEvents ?? 40_000_000;
  const rng = new Rng(window.seed);
  const heap = new Heap();
  let now = 0;
  let seq = 0;
  let events = 0;
  let truncated = false;

  const bucket = (): number => Math.min(buckets - 1, Math.max(0, Math.floor(now / window.bucket_s)));
  const at = (t: number, fn: () => void): void => {
    heap.push({ t, seq: seq++, fn });
  };

  const services = new Map<string, ServiceRt>();
  const streams = new Map<string, StreamRt>();
  const consumers = new Map<string, ConsumerRt>();
  const sources: SourceRt[] = [];
  const nodeRecs: Record<string, Series> = {};
  const edgeRecs: Record<string, Series> = {};

  const recorder = (id: string, into: Record<string, Series>): Recorder => {
    const rec = new Recorder(buckets);
    into[id] = rec.series;
    return rec;
  };

  const outages = new Map<string, Fault[]>();
  const slowdowns = new Map<string, Fault[]>();
  for (const fault of model.faults) {
    const into = fault.type === "outage" ? outages : slowdowns;
    into.set(fault.node, [...(into.get(fault.node) ?? []), fault]);
  }
  const outageUntil = (id: string): number | null => {
    const list = outages.get(id);
    if (!list) return null;
    for (const fault of list) if (now >= fault.from && now < fault.to) return fault.to;
    return null;
  };
  const slowdown = (id: string): number => {
    const list = slowdowns.get(id);
    if (!list) return 1;
    let factor = 1;
    for (const fault of list) if (now >= fault.from && now < fault.to) factor *= fault.factor;
    return factor;
  };

  const podLimit = (svc: ServiceRt, pod: Pod): number =>
    typeof svc.node.concurrency === "number" ? svc.node.concurrency : Math.max(1, Math.floor(pod.limit));

  const newPod = (svc: ServiceRt): Pod => ({
    idx: svc.pods.length,
    inflight: 0,
    queue: new Deque<Item>(),
    limit: typeof svc.node.concurrency === "number" ? svc.node.concurrency : svc.node.concurrency.start,
    active: true,
  });

  const edgeRts = new Map<string, EdgeRt>();
  for (const edge of model.edges) {
    edgeRts.set(edge.id, {
      edge,
      rec: recorder(edge.id, edgeRecs),
      pools: new Map(),
      windowStart: 0,
      calls: 0,
      fails: 0,
      openUntil: -1,
    });
  }
  const outEdges = (id: string): EdgeRt[] =>
    model.edges
      .filter((edge) => edge.from === id && edge.mode !== "subscribe")
      .map((edge) => edgeRts.get(edge.id) as EdgeRt);

  for (const node of model.nodes) {
    if (node.type === "service") {
      const svc: ServiceRt = {
        node,
        rec: recorder(node.id, nodeRecs),
        pods: [],
        active: null,
        rr: 0,
        tokens: node.rate_limit?.burst ?? 0,
        tokenT: 0,
        pendingAdds: 0,
        belowSince: null,
        utilSum: 0,
        utilN: 0,
        out: outEdges(node.id),
      };
      for (let i = 0; i < node.pods; i++) svc.pods.push(newPod(svc));
      services.set(node.id, svc);
    } else if (node.type === "stream") {
      streams.set(node.id, { node, rec: recorder(node.id, nodeRecs), groups: [] });
    } else if (node.type === "source") {
      const out = outEdges(node.id);
      const weights = node.ops.map((op) => op.weight);
      const peakBase = Math.max(node.rate, ...node.steps.map((step) => step.rate));
      const peakHour = node.hourly ? Math.max(...node.hourly) : 1;
      const peakBurst = node.bursts.reduce((acc, burst) => acc * Math.max(1, burst.multiplier), 1);
      sources.push({
        index: sources.length,
        node,
        rec: recorder(node.id, nodeRecs),
        out,
        weights,
        total: weights.reduce((a, b) => a + b, 0),
        lambdaMax: node.enabled ? peakBase * peakHour * peakBurst : 0,
      });
    }
  }
  for (const node of model.nodes) {
    if (node.type !== "consumer") continue;
    const input = model.edges.find((edge) => edge.to === node.id && edge.mode === "subscribe");
    const stream = input ? streams.get(input.from) : undefined;
    if (!stream) continue;
    const partitions = stream.node.partitions;
    const pods: ConsumerPod[] = Array.from({ length: node.pods }, (_, idx) => ({
      idx,
      busy: false,
      wakeAt: null,
      pending: 0,
      parts: [],
      cursor: 0,
    }));
    const owner: ConsumerPod[] = [];
    for (let p = 0; p < partitions; p++) {
      const pod = pods[p % pods.length] as ConsumerPod;
      pod.parts.push(p);
      owner.push(pod);
    }
    const consumer: ConsumerRt = {
      node,
      rec: recorder(node.id, nodeRecs),
      parts: Array.from({ length: partitions }, () => new Deque<Msg>()),
      pods,
      owner,
      out: outEdges(node.id),
      retention_s: stream.node.retention_s,
    };
    consumers.set(node.id, consumer);
    stream.groups.push(consumer);
  }

  const backoff = (base: number, max: number, attempt: number, jitter: boolean): number => {
    const delay = Math.min(max, base * 2 ** attempt);
    return jitter ? delay * rng.next() : delay;
  };

  const acquire = (er: EdgeRt, key: string, fn: () => void): (() => void) | null => {
    const size = er.edge.pool_size;
    if (size === null) {
      fn();
      return null;
    }
    let pool = er.pools.get(key);
    if (!pool) {
      pool = { used: 0, waiters: new Deque() };
      er.pools.set(key, pool);
    }
    const p = pool;
    const release = (): void => {
      const next = p.waiters.shift();
      if (next) next();
      else p.used--;
    };
    if (p.used < size) {
      p.used++;
      fn();
    } else {
      er.rec.count("pool_waits", bucket());
      p.waiters.push(fn);
    }
    return release;
  };

  const breakerAllows = (er: EdgeRt): boolean => er.edge.circuit_breaker === null || now >= er.openUntil;

  const breakerRecord = (er: EdgeRt, ok: boolean): void => {
    const cb = er.edge.circuit_breaker;
    if (!cb) return;
    if (now - er.windowStart > cb.window_s) {
      er.windowStart = now;
      er.calls = 0;
      er.fails = 0;
    }
    er.calls++;
    if (!ok) er.fails++;
    if (er.calls >= cb.min_calls && er.fails / er.calls >= cb.failure_ratio) {
      er.openUntil = now + cb.open_s;
      er.rec.count("breaker_opened", bucket());
      er.windowStart = now;
      er.calls = 0;
      er.fails = 0;
    }
  };

  const deliver = (target: string, req: Req, done: Done): void => {
    const svc = services.get(target);
    if (svc) {
      serviceHandle(svc, req, done);
      return;
    }
    const stream = streams.get(target);
    if (stream) {
      publish(stream, req);
      done(OK);
      return;
    }
    done({ ok: false, reason: "no_handler", retryAfter: null });
  };

  const callEdge = (er: EdgeRt, caller: string, req: Req, done: Done): void => {
    const { edge } = er;
    if (edge.p < 1 && rng.next() >= edge.p) {
      done(OK);
      return;
    }
    const attempt = (n: number): void => {
      er.rec.count("calls", bucket());
      const finish = (result: Result): void => {
        breakerRecord(er, result.ok);
        if (!result.ok) {
          er.rec.count(`failed.${result.reason}`, bucket());
          if (edge.mode === "publish") streams.get(edge.to)?.rec.count("publish_lost", bucket());
          const retry = edge.retry;
          if (retry && n < retry.attempts && (retry.on === null || retry.on.includes(result.reason))) {
            er.rec.count("retries", bucket());
            let delay = backoff(retry.backoff_s, retry.max_backoff_s, n, retry.jitter);
            if (retry.honor_retry_after && result.retryAfter !== null) delay = Math.max(delay, result.retryAfter);
            at(now + delay, () => attempt(n + 1));
            return;
          }
        } else {
          er.rec.count("ok", bucket());
        }
        done(result);
      };
      if (!breakerAllows(er)) {
        finish({ ok: false, reason: "circuit_open", retryAfter: null });
        return;
      }
      const started = now;
      let release: (() => void) | null = null;
      let settled = false;
      const settle = (result: Result): void => {
        if (settled) return;
        settled = true;
        er.rec.hist("latency", bucket(), now - started);
        if (release) release();
        finish(result);
      };
      release = acquire(er, caller, () => {
        if (edge.error_rate > 0 && rng.next() < edge.error_rate) {
          settle({ ok: false, reason: "network_error", retryAfter: null });
          return;
        }
        if (edge.timeout_s !== null) {
          at(now + edge.timeout_s, () => settle({ ok: false, reason: "timeout", retryAfter: null }));
        }
        deliver(edge.to, req, settle);
      });
    };
    attempt(0);
  };

  const runDownstream = (edges: EdgeRt[], caller: string, req: Req, done: Done): void => {
    let i = 0;
    const next = (): void => {
      while (i < edges.length) {
        const er = edges[i++] as EdgeRt;
        if (er.edge.ops && !er.edge.ops.includes(req.op)) continue;
        if (er.edge.mode === "call") {
          callEdge(er, caller, req, (result) => (result.ok ? next() : done(result)));
          return;
        }
        callEdge(er, caller, req, () => undefined);
      }
      done(OK);
    };
    next();
  };

  const distinctKeys = (req: Req): number => (req.keys ? new Set(req.keys).size : 1);

  const pickPod = (svc: ServiceRt): Pod | undefined => {
    if (!svc.active) svc.active = svc.pods.filter((pod) => pod.active);
    const active = svc.active;
    if (active.length === 0) return undefined;
    if (svc.node.lb === "random") return active[Math.floor(rng.next() * active.length)];
    if (svc.node.lb === "least") {
      let best = active[0] as Pod;
      for (const pod of active) {
        if (pod.inflight + pod.queue.length < best.inflight + best.queue.length) best = pod;
      }
      return best;
    }
    svc.rr = (svc.rr + 1) % active.length;
    return active[svc.rr];
  };

  const updateLimiter = (svc: ServiceRt, pod: Pod, latency: number, ok: boolean): void => {
    if (typeof svc.node.concurrency === "number") return;
    const a: Adaptive = svc.node.concurrency;
    if (!ok || latency > a.target_latency_s) pod.limit = Math.max(a.min, pod.limit * (1 - a.decrease));
    else pod.limit = Math.min(a.max, pod.limit + 1 / pod.limit);
  };

  const drain = (svc: ServiceRt, pod: Pod): void => {
    while (pod.queue.length > 0 && pod.inflight < podLimit(svc, pod)) {
      const item = pod.queue.shift();
      if (item) start(svc, pod, item);
    }
  };

  const start = (svc: ServiceRt, pod: Pod, item: Item): void => {
    const { node, rec } = svc;
    const wait = now - item.enq;
    rec.hist("wait", bucket(), wait);
    if (node.queue_timeout_s !== null && wait > node.queue_timeout_s) {
      rec.count("rejected.queue_timeout", bucket());
      item.done({ ok: false, reason: "queue_timeout", retryAfter: null });
      return;
    }
    pod.inflight++;
    const startedAt = now;
    const dist = node.ops[item.req.op] ?? node.service_time;
    const work = rng.sample(dist) * slowdown(node.id) + node.per_record_s * item.req.records;
    at(now + work, () => {
      runDownstream(svc.out, `${node.id}#${pod.idx}`, item.req, (result) => {
        pod.inflight--;
        let outcome = result;
        if (outcome.ok && node.error_rate > 0 && rng.next() < node.error_rate) {
          outcome = { ok: false, reason: "error", retryAfter: null };
        }
        const b = bucket();
        if (outcome.ok) rec.count("completed", b);
        else rec.count(`failed.${outcome.reason}`, b);
        rec.hist("latency", b, now - item.enq);
        rec.hist("service", b, now - startedAt);
        updateLimiter(svc, pod, now - startedAt, outcome.ok);
        item.done(outcome);
        drain(svc, pod);
      });
    });
  };

  const serviceHandle = (svc: ServiceRt, req: Req, done: Done): void => {
    const { node, rec } = svc;
    const b = bucket();
    rec.count("arrivals", b);
    const reject = (reason: string, retryAfter: number | null = null): void => {
      rec.count(`rejected.${reason}`, b);
      done({ ok: false, reason, retryAfter });
    };
    if (outageUntil(node.id) !== null) {
      reject("unavailable");
      return;
    }
    if (node.rate_limit) {
      svc.tokens = Math.min(node.rate_limit.burst, svc.tokens + (now - svc.tokenT) * node.rate_limit.rps);
      svc.tokenT = now;
      if (svc.tokens < 1) {
        reject("rate_limited", node.retry_after_s);
        return;
      }
      svc.tokens -= 1;
    }
    if (node.key_limit && distinctKeys(req) > node.key_limit.max_distinct) {
      reject(node.key_limit.reason);
      return;
    }
    const pod = pickPod(svc);
    if (!pod) {
      reject("unavailable");
      return;
    }
    const item: Item = { req, done, enq: now };
    const limit = podLimit(svc, pod);
    if (pod.inflight < limit && pod.queue.length === 0) {
      start(svc, pod, item);
      return;
    }
    const cap = node.queue_cap === "limit" ? limit : node.queue_cap;
    if (pod.queue.length < cap) pod.queue.push(item);
    else reject(node.overflow_reason, node.retry_after_s);
  };

  const oldestFor = (consumer: ConsumerRt, pod: ConsumerPod): number => {
    let oldest = Infinity;
    for (const p of pod.parts) {
      const front = consumer.parts[p]?.peek();
      if (front && front.t < oldest) oldest = front.t;
    }
    return oldest;
  };

  const schedulePoll = (consumer: ConsumerRt, pod: ConsumerPod, t: number): void => {
    if (pod.wakeAt !== null && pod.wakeAt <= t) return;
    pod.wakeAt = t;
    at(t, () => {
      if (pod.wakeAt !== t) return;
      pod.wakeAt = null;
      poll(consumer, pod);
    });
  };

  const expire = (consumer: ConsumerRt): void => {
    const cutoff = now - consumer.retention_s;
    consumer.parts.forEach((part, p) => {
      let front = part.peek();
      while (front && front.t < cutoff) {
        part.shift();
        const owner = consumer.owner[p];
        if (owner) owner.pending--;
        consumer.rec.count("expired", bucket(), front.req.records);
        front = part.peek();
      }
    });
  };

  const afterBatch = (consumer: ConsumerRt, pod: ConsumerPod): void => {
    pod.busy = false;
    if (pod.pending >= consumer.node.max_records) schedulePoll(consumer, pod, now);
    else if (pod.pending > 0) schedulePoll(consumer, pod, Math.max(now, oldestFor(consumer, pod) + consumer.node.max_wait_s));
  };

  const processBatch = (consumer: ConsumerRt, pod: ConsumerPod, batch: Req, attempt: number): void => {
    const { node, rec } = consumer;
    runDownstream(consumer.out, `${node.id}#${pod.idx}`, batch, (result) => {
      const b = bucket();
      if (result.ok) {
        rec.count("delivered", b, batch.records);
        rec.count("batches", b);
        for (const t of batch.times ?? []) rec.hist("freshness", b, now - t);
        afterBatch(consumer, pod);
        return;
      }
      rec.count("failed_batches", b);
      rec.count(`failed.${result.reason}`, b);
      const policy = node.on_failure;
      const retryable = policy.policy === "block" || (policy.policy === "retry" && attempt < policy.attempts);
      if (retryable) {
        rec.count("retries", b);
        at(now + backoff(policy.backoff_s, policy.max_backoff_s, attempt, true), () =>
          processBatch(consumer, pod, batch, attempt + 1),
        );
        return;
      }
      if (policy.policy === "retry" && policy.then === "dlq") rec.count("dlq", b, batch.records);
      else {
        rec.count("lost", b, batch.records);
        rec.count(`lost.${result.reason}`, b, batch.records);
      }
      afterBatch(consumer, pod);
    });
  };

  const poll = (consumer: ConsumerRt, pod: ConsumerPod): void => {
    if (pod.busy) return;
    const { node, rec } = consumer;
    const until = outageUntil(node.id);
    if (until !== null) {
      schedulePoll(consumer, pod, until);
      return;
    }
    expire(consumer);
    const msgs: Msg[] = [];
    let records = 0;
    let empty = 0;
    while (records < node.max_records && empty < pod.parts.length) {
      const p = pod.parts[pod.cursor % pod.parts.length] as number;
      pod.cursor++;
      const msg = consumer.parts[p]?.shift();
      if (!msg) {
        empty++;
        continue;
      }
      empty = 0;
      pod.pending--;
      msgs.push(msg);
      records += msg.req.records;
    }
    if (msgs.length === 0) return;
    pod.busy = true;
    const keys: number[] = [];
    const times: number[] = [];
    for (const msg of msgs) {
      keys.push(msg.req.key);
      times.push(msg.t);
    }
    rec.count("records_in", bucket(), records);
    const batch: Req = { op: "batch", key: 0, records, keys, times, born: now };
    const work = rng.sample(node.service_time) * slowdown(node.id) + node.per_record_s * records;
    at(now + work, () => processBatch(consumer, pod, batch, 0));
  };

  const publish = (stream: StreamRt, req: Req): void => {
    const b = bucket();
    stream.rec.count("published", b, req.records);
    const p = Math.abs(req.key) % stream.node.partitions;
    for (const consumer of stream.groups) {
      consumer.parts[p]?.push({ req, t: now });
      const pod = consumer.owner[p];
      if (!pod) continue;
      pod.pending++;
      if (pod.busy) continue;
      if (pod.pending >= consumer.node.max_records) schedulePoll(consumer, pod, now);
      else if (pod.wakeAt === null) schedulePoll(consumer, pod, now + consumer.node.max_wait_s);
    }
  };

  const rateAt = (src: SourceNode, t: number): number => {
    let base = src.rate;
    for (const step of src.steps) if (t >= step.at) base = step.rate;
    if (src.hourly) {
      const hour = Math.floor((window.start_ms / 1000 + t) / 3600) % 24;
      base *= src.hourly[hour] ?? 1;
    }
    for (const burst of src.bursts) if (t >= burst.at && t < burst.at + burst.duration_s) base *= burst.multiplier;
    return base;
  };

  const scheduleArrival = (src: SourceRt, from: number): void => {
    if (src.lambdaMax <= 0) return;
    let t = from;
    for (;;) {
      t += -Math.log(1 - rng.next()) / src.lambdaMax;
      if (t >= end) return;
      if (rng.next() * src.lambdaMax < rateAt(src.node, t)) break;
    }
    at(t, () => {
      arrive(src);
      scheduleArrival(src, now);
    });
  };

  const arrive = (src: SourceRt): void => {
    let pick = rng.next() * src.total;
    let index = 0;
    while (index < src.weights.length - 1 && pick >= (src.weights[index] ?? 0)) {
      pick -= src.weights[index] ?? 0;
      index++;
    }
    const op = src.node.ops[index] ?? { name: "default", keys: 1, records: 1, weight: 1 };
    const req: Req = {
      op: op.name,
      key: (src.index * 64 + index) * 1_000_003 + Math.floor(rng.next() * op.keys),
      records: op.records,
      keys: null,
      times: null,
      born: now,
    };
    const b = bucket();
    src.rec.count("arrivals", b);
    src.rec.count(`arrivals.${op.name}`, b);
    runDownstream(src.out, src.node.id, req, (result) => {
      const done = bucket();
      if (result.ok) src.rec.count("completed", done);
      else src.rec.count(`failed.${result.reason}`, done);
      src.rec.hist("latency", done, now - req.born);
    });
  };

  const autoscale = (svc: ServiceRt): void => {
    const cfg = svc.node.autoscale;
    if (!cfg) return;
    const active = svc.pods.filter((pod) => pod.active).length;
    const util = svc.utilN ? svc.utilSum / svc.utilN : 0;
    svc.utilSum = 0;
    svc.utilN = 0;
    const desired = Math.min(cfg.max, Math.max(cfg.min, Math.ceil((active * util) / cfg.target_utilization)));
    if (desired > active + svc.pendingAdds) {
      svc.belowSince = null;
      for (let i = active + svc.pendingAdds; i < desired; i++) {
        svc.pendingAdds++;
        at(now + cfg.up_lag_s, () => {
          svc.pendingAdds--;
          const idle = svc.pods.find((pod) => !pod.active);
          if (idle) {
            idle.active = true;
            idle.limit = typeof svc.node.concurrency === "number" ? svc.node.concurrency : svc.node.concurrency.start;
          } else svc.pods.push(newPod(svc));
          svc.active = null;
          svc.rec.count("scale_up", bucket());
        });
      }
    } else if (desired < active) {
      if (svc.belowSince === null) svc.belowSince = now;
      else if (now - svc.belowSince >= cfg.down_after_s) {
        const victim = [...svc.pods].reverse().find((pod) => pod.active);
        if (victim) victim.active = false;
        svc.active = null;
        svc.rec.count("scale_down", bucket());
        svc.belowSince = now;
      }
    } else {
      svc.belowSince = null;
    }
    at(now + cfg.interval_s, () => autoscale(svc));
  };

  const sampleEvery = Math.min(60, window.bucket_s / 10);
  const sample = (): void => {
    const b = bucket();
    for (const svc of services.values()) {
      let inflight = 0;
      let queue = 0;
      let capacity = 0;
      let limitSum = 0;
      let active = 0;
      for (const pod of svc.pods) {
        inflight += pod.inflight;
        queue += pod.queue.length;
        if (!pod.active) continue;
        active++;
        capacity += podLimit(svc, pod);
        limitSum += pod.limit;
      }
      svc.rec.gauge("inflight", b, inflight);
      svc.rec.gauge("queue", b, queue);
      svc.rec.gauge("pods", b, active);
      svc.rec.gauge("utilization", b, capacity ? Math.min(1, inflight / capacity) : 0);
      if (typeof svc.node.concurrency !== "number") svc.rec.gauge("limit", b, active ? limitSum / active : 0);
      if (capacity) {
        svc.utilSum += (inflight + queue) / capacity;
        svc.utilN++;
      }
      if (svc.node.cost_per_pod_hour) svc.rec.count("cost", b, (active * sampleEvery * svc.node.cost_per_pod_hour) / 3600);
    }
    for (const stream of streams.values()) {
      let lag = 0;
      for (const consumer of stream.groups) {
        expire(consumer);
        lag = Math.max(lag, consumer.pods.reduce((acc, pod) => acc + pod.pending, 0));
      }
      stream.rec.gauge("lag", b, lag);
    }
    for (const consumer of consumers.values()) {
      consumer.rec.gauge("lag", b, consumer.pods.reduce((acc, pod) => acc + pod.pending, 0));
      consumer.rec.gauge("busy_pods", b, consumer.pods.filter((pod) => pod.busy).length);
      consumer.rec.gauge("pods", b, consumer.pods.length);
      if (consumer.node.cost_per_pod_hour) {
        consumer.rec.count("cost", b, (consumer.pods.length * sampleEvery * consumer.node.cost_per_pod_hour) / 3600);
      }
    }
    for (const src of sources) src.rec.gauge("rate", b, src.lambdaMax > 0 ? rateAt(src.node, now) : 0);
    if (now + sampleEvery < end) at(now + sampleEvery, sample);
  };

  for (const src of sources) scheduleArrival(src, 0);
  for (const svc of services.values()) if (svc.node.autoscale) at(svc.node.autoscale.interval_s, () => autoscale(svc));
  at(0, sample);

  for (;;) {
    const ev = heap.pop();
    if (!ev || ev.t > end) break;
    now = ev.t;
    ev.fn();
    events++;
    if (events >= maxEvents) {
      truncated = true;
      break;
    }
  }

  return {
    name: model.name,
    params: model.params,
    start_ms: window.start_ms,
    hours: window.hours,
    bucket_s: window.bucket_s,
    buckets,
    nodes: nodeRecs,
    edges: edgeRecs,
    events,
    truncated,
    wall_ms: Math.round(performance.now() - wallStart),
  };
}
