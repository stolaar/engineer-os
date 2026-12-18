import { describe, expect, test } from "bun:test";
import { simulate } from "../../skills/infra-flow-sim/scripts/engine.ts";
import { buildModel, paramValues, parseRawModel } from "../../skills/infra-flow-sim/scripts/model.ts";
import { summarize } from "../../skills/infra-flow-sim/scripts/metrics.ts";

function factorial(n: number): number {
  let r = 1;
  for (let i = 2; i <= n; i++) r *= i;
  return r;
}

function erlangCWait(lambda: number, mu: number, c: number): number {
  const a = lambda / mu;
  const rho = a / c;
  let sum = 0;
  for (let k = 0; k < c; k++) sum += a ** k / factorial(k);
  const tail = (a ** c / factorial(c)) * (1 / (1 - rho));
  const pWait = tail / (sum + tail);
  return pWait / (c * mu - lambda);
}

function erlangB(a: number, c: number): number {
  let b = 1;
  for (let k = 1; k <= c; k++) {
    b = (a * b) / (k + a * b);
  }
  return b;
}

function runModel(spec: Record<string, unknown>) {
  const raw = parseRawModel(spec);
  const model = buildModel(raw, paramValues(raw, "baseline"));
  const result = simulate(model);
  return { result, metrics: summarize(result) };
}

describe("queueing theory checks", () => {
  test("M/M/c mean wait matches Erlang C", () => {
    // lambda = 12/s, mean service = 0.2s (mu = 5/s), c = 3 -> rho = 0.8
    const expectedWait = erlangCWait(12, 5, 3);
    const { metrics } = runModel({
      name: "M/M/3",
      window: { hours: 1, seed: 42, bucket_minutes: 60 },
      nodes: [
        { id: "src", type: "source", rate: 12 },
        { id: "svc", type: "service", pods: 1, concurrency: 3, queue_cap: 1000, service_time: { dist: "exp", mean: 0.2 } },
      ],
      edges: [{ from: "src", to: "svc" }],
    });
    const simWait = metrics["svc.wait.mean"] ?? 0;
    expect(Math.abs(simWait - expectedWait) / expectedWait).toBeLessThan(0.12);
  });

  test("Erlang B shed ratio with queue_cap: 0", () => {
    // lambda = 10/s, mean service = 0.5s (a = 5), c = 4
    const expectedBlock = erlangB(5, 4);
    const { metrics } = runModel({
      name: "M/M/4/4",
      window: { hours: 1, seed: 7, bucket_minutes: 60 },
      nodes: [
        { id: "src", type: "source", rate: 10 },
        { id: "svc", type: "service", pods: 1, concurrency: 4, queue_cap: 0, service_time: { dist: "exp", mean: 0.5 } },
      ],
      edges: [{ from: "src", to: "svc" }],
    });
    const simBlock = metrics["svc.rejected_ratio"] ?? 0;
    expect(Math.abs(simBlock - expectedBlock)).toBeLessThan(0.03);
  });
});

describe("engine mechanics", () => {
  test("adaptive limiter cuts on slow responses and grows on fast responses", () => {
    // First 30m: slowdown makes service_time = 0.8s (> target 0.2s) -> limit drops.
    // Next 30m: normal service_time = 0.02s (< target 0.2s) -> limit recovers.
    const { result } = runModel({
      name: "Adaptive",
      window: { hours: 1, seed: 3, bucket_minutes: 30 },
      nodes: [
        { id: "src", type: "source", rate: 20 },
        {
          id: "svc",
          type: "service",
          pods: 1,
          concurrency: { adaptive: { start: 10, min: 1, max: 10, target_latency_s: 0.2, decrease: 0.3 } },
          queue_cap: "limit",
          service_time: 0.02,
        },
      ],
      edges: [{ from: "src", to: "svc" }],
      faults: [{ node: "svc", type: "slowdown", from: 0, to: 1800, factor: 40 }],
    });
    const b0 = summarize(result, 0, 1);
    const b1 = summarize(result, 1, 2);
    expect(b0["svc.limit.mean"] ?? 10).toBeLessThan(3);
    expect(b1["svc.limit.mean"] ?? 0).toBeGreaterThan(8);
  });

  test("timeout, retry, and circuit breaker with constant service times", () => {
    const { metrics } = runModel({
      name: "TimeoutRetryBreaker",
      window: { hours: 0.1, seed: 5, bucket_minutes: 6 },
      nodes: [
        { id: "src", type: "source", rate: 5 },
        { id: "slow", type: "service", pods: 1, concurrency: 50, queue_cap: 50, service_time: 2.0 },
      ],
      edges: [
        {
          from: "src",
          to: "slow",
          timeout_s: 0.2,
          retry: { attempts: 2, backoff_s: 0.05, max_backoff_s: 0.2, jitter: false, on: ["timeout"] },
          circuit_breaker: { failure_ratio: 0.5, min_calls: 10, window_s: 10, open_s: 5 },
        },
      ],
    });
    expect(metrics["src->slow.failed.timeout"] ?? 0).toBeGreaterThan(0);
    expect(metrics["src->slow.retries"] ?? 0).toBeGreaterThan(0);
    expect(metrics["src->slow.breaker_opened"] ?? 0).toBeGreaterThan(0);
    expect(metrics["src->slow.failed.circuit_open"] ?? 0).toBeGreaterThan(0);
  });

  test("consumer commit vs retry/dlq vs block with key_limit", () => {
    const makeConsumerModel = (policy: "commit" | "retry" | "block") => ({
      name: `Consumer-${policy}`,
      window: { hours: 0.1, seed: 9, bucket_minutes: 6 },
      nodes: [
        { id: "src", type: "source", rate: 50, ops: [{ name: "ev", keys: 200 }] },
        { id: "topic", type: "stream", partitions: 1, retention_s: 3600 },
        {
          id: "loader",
          type: "consumer",
          pods: 1,
          max_records: 100,
          max_wait_s: 1,
          service_time: 0.01,
          on_failure: { policy, attempts: 2, backoff_s: 0.1, max_backoff_s: 0.5, then: "dlq" },
        },
        {
          id: "wh",
          type: "service",
          pods: 1,
          concurrency: 4,
          service_time: 0.01,
          key_limit: { max_distinct: 10, reason: "too_many_partitions" },
        },
      ],
      edges: [
        { from: "src", to: "topic" },
        { from: "topic", to: "loader" },
        { from: "loader", to: "wh" },
      ],
    });

    const commitM = runModel(makeConsumerModel("commit")).metrics;
    expect(commitM["loader.lost"] ?? 0).toBeGreaterThan(0);
    expect(commitM["loader.lost.too_many_partitions"] ?? 0).toBeGreaterThan(0);
    expect(commitM["loader.dlq"] ?? 0).toBe(0);

    const retryM = runModel(makeConsumerModel("retry")).metrics;
    expect(retryM["loader.dlq"] ?? 0).toBeGreaterThan(0);
    expect(retryM["loader.retries"] ?? 0).toBeGreaterThan(0);
    expect(retryM["loader.lost"] ?? 0).toBe(0);

    const blockM = runModel(makeConsumerModel("block")).metrics;
    expect(blockM["loader.lost"] ?? 0).toBe(0);
    expect(blockM["loader.dlq"] ?? 0).toBe(0);
    expect(blockM["loader.lag.max"] ?? 0).toBeGreaterThan(100);
  });

  test("stream retention expiry drops unconsumed old messages", () => {
    const { metrics } = runModel({
      name: "Retention",
      window: { hours: 0.1, seed: 12, bucket_minutes: 6 },
      nodes: [
        { id: "src", type: "source", rate: 10 },
        { id: "topic", type: "stream", partitions: 1, retention_s: 15 },
        {
          id: "c",
          type: "consumer",
          pods: 1,
          max_records: 5,
          max_wait_s: 1,
          service_time: 0.01,
          on_failure: { policy: "block", backoff_s: 1, max_backoff_s: 2 },
        },
        { id: "down", type: "service", pods: 1, concurrency: 1, service_time: 0.01 },
      ],
      edges: [
        { from: "src", to: "topic" },
        { from: "topic", to: "c" },
        { from: "c", to: "down" },
      ],
      faults: [{ node: "down", type: "outage", from: 0, to: 120 }],
    });
    expect(metrics["c.expired"] ?? 0).toBeGreaterThan(0);
  });

  test("autoscale scales up during high load and back down afterward", () => {
    const { result } = runModel({
      name: "Autoscale",
      window: { hours: 1, seed: 15, bucket_minutes: 20 },
      nodes: [
        {
          id: "src",
          type: "source",
          rate: 2,
          steps: [
            { at: 600, rate: 25 },
            { at: 1800, rate: 1 },
          ],
        },
        {
          id: "svc",
          type: "service",
          pods: 1,
          concurrency: 4,
          queue_cap: 200,
          service_time: 0.4,
          autoscale: { min: 1, max: 8, target_utilization: 0.5, interval_s: 30, up_lag_s: 30, down_after_s: 120 },
        },
      ],
      edges: [{ from: "src", to: "svc" }],
    });
    const all = summarize(result);
    const mid = summarize(result, 1, 2);
    const end = summarize(result, 2, 3);
    expect(all["svc.scale_up"] ?? 0).toBeGreaterThan(0);
    expect(all["svc.scale_down"] ?? 0).toBeGreaterThan(0);
    expect(mid["svc.pods.max"] ?? 0).toBeGreaterThan(2);
    expect(end["svc.pods.min"] ?? 99).toBeLessThan(mid["svc.pods.max"] ?? 0);
  });

  test("same seed produces identical results", () => {
    const spec = {
      name: "Determinism",
      window: { hours: 0.25, seed: 12345, bucket_minutes: 15 },
      nodes: [
        { id: "src", type: "source", rate: 15 },
        { id: "svc", type: "service", pods: 2, concurrency: 4, queue_cap: 16, service_time: { dist: "lognormal", p50: 0.05, p95: 0.3 } },
      ],
      edges: [{ from: "src", to: "svc" }],
    };
    const r1 = runModel(spec);
    const r2 = runModel(spec);
    expect(r1.result.events).toBe(r2.result.events);
    expect(r1.metrics).toEqual(r2.metrics);
  });
});
