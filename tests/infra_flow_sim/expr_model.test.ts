import { describe, expect, test } from "bun:test";
import { evalExpr, ExprError } from "../../skills/infra-flow-sim/scripts/expr.ts";
import { buildModel, lint, ModelError, paramValues, parseRawModel } from "../../skills/infra-flow-sim/scripts/model.ts";
import { metricValue, runVariant, summarize } from "../../skills/infra-flow-sim/scripts/metrics.ts";

describe("expr evaluator", () => {
  test("arithmetic, precedence, comparisons, logic, ternary, functions, and strings", () => {
    const env = { a: 3, b: 4, flag: true, mode: "retry" };
    expect(evalExpr("a + b * 2", env)).toBe(11);
    expect(evalExpr("(a + b) * 2", env)).toBe(14);
    expect(evalExpr("-a + 10", env)).toBe(7);
    expect(evalExpr("b % a", env)).toBe(1);
    expect(evalExpr("a < b && flag", env)).toBe(true);
    expect(evalExpr("a > b || !flag", env)).toBe(false);
    expect(evalExpr("mode == 'retry' ? 10 : 20", env)).toBe(10);
    expect(evalExpr("mode != 'retry' ? 10 : 20", env)).toBe(20);
    expect(evalExpr("min(10, a, b)", env)).toBe(3);
    expect(evalExpr("max(1, a, b)", env)).toBe(4);
    expect(evalExpr("ceil(1.2) + floor(2.9) + round(3.6) + abs(-5)", env)).toBe(2 + 2 + 4 + 5);
  });

  test("rejects unknown identifiers, unknown functions, and syntax errors", () => {
    expect(() => evalExpr("missing + 1", {})).toThrow(ExprError);
    expect(() => evalExpr("sqrt(4)", {})).toThrow(ExprError);
    expect(() => evalExpr("'unterminated", {})).toThrow(ExprError);
    expect(() => evalExpr("1 +", {})).toThrow(ExprError);
  });
});

describe("model parsing, references, and validation", () => {
  test("resolves $param and =expr references and variant overrides", () => {
    const raw = parseRawModel({
      name: "Ref test",
      params: {
        base_rate: 10,
        scale: 2,
        enable_edge: true,
      },
      variants: {
        doubled: { params: { scale: 4 } },
      },
      nodes: [
        { id: "src", type: "source", rate: "=base_rate * scale" },
        { id: "svc", type: "service", pods: "$scale", concurrency: 4, service_time: 0.01 },
      ],
      edges: [{ from: "src", to: "svc", enabled: "$enable_edge" }],
    });

    const baseModel = buildModel(raw, paramValues(raw, "baseline"));
    expect(baseModel.nodes[0]?.type === "source" && baseModel.nodes[0].rate).toBe(20);
    expect(baseModel.nodes[1]?.type === "service" && baseModel.nodes[1].pods).toBe(2);

    const varModel = buildModel(raw, paramValues(raw, "doubled"));
    expect(varModel.nodes[0]?.type === "source" && varModel.nodes[0].rate).toBe(40);
    expect(varModel.nodes[1]?.type === "service" && varModel.nodes[1].pods).toBe(4);
  });

  test("rejects unknown keys", () => {
    expect(() =>
      parseRawModel({
        name: "Bad",
        bogus_top: 123,
      }),
    ).toThrow(ModelError);

    const raw = parseRawModel({
      name: "Bad node key",
      nodes: [{ id: "svc", type: "service", bogus_field: 1 }],
    });
    expect(() => buildModel(raw, {})).toThrow(ModelError);
  });

  test("rejects synchronous call cycles", () => {
    const raw = parseRawModel({
      name: "Cycle",
      nodes: [
        { id: "src", type: "source", rate: 1 },
        { id: "a", type: "service", service_time: 0.01 },
        { id: "b", type: "service", service_time: 0.01 },
      ],
      edges: [
        { from: "src", to: "a" },
        { from: "a", to: "b" },
        { from: "b", to: "a" },
      ],
    });
    expect(() => buildModel(raw, {})).toThrow(/cycle/i);
  });

  test("rejects consumer without a stream", () => {
    const raw = parseRawModel({
      name: "Orphan consumer",
      nodes: [
        { id: "c", type: "consumer" },
        { id: "svc", type: "service", service_time: 0.01 },
      ],
      edges: [{ from: "c", to: "svc" }],
    });
    expect(() => buildModel(raw, {})).toThrow(/exactly one edge from a stream/i);
  });

  test("rejects unknown variant, unknown param, and unknown metric", () => {
    const raw = parseRawModel({
      name: "Unknowns",
      params: { r: 5 },
      nodes: [
        { id: "src", type: "source", rate: "$r" },
        { id: "svc", type: "service", service_time: 0.01 },
      ],
      edges: [{ from: "src", to: "svc" }],
    });
    expect(() => paramValues(raw, "nope")).toThrow(/unknown variant/i);
    expect(() => paramValues(raw, "baseline", { nope: 1 })).toThrow(/unknown parameter/i);

    const run = runVariant(raw, "baseline");
    const metrics = summarize(run.result);
    expect(() => metricValue(run.result, metrics, "ghost.arrivals")).toThrow(/unknown metric/i);
  });

  test("evaluates guardrails with hyphen-to-underscore env names", () => {
    const raw = parseRawModel({
      name: "Guardrails",
      params: { cap: 2 },
      nodes: [
        { id: "src", type: "source", rate: 1 },
        { id: "my-svc", type: "service", pods: 2, concurrency: "$cap", service_time: 0.01 },
      ],
      edges: [{ from: "src", to: "my-svc", timeout_s: 1 }],
      guardrails: [
        { expr: "my_svc.pods * my_svc.concurrency >= 8", level: "error", message: "need 8 slots" },
        { expr: "src__my_svc.timeout_s >= 2", level: "warning", message: "timeout too tight" },
      ],
    });
    const model = buildModel(raw, paramValues(raw, "baseline"));
    const { errors, warnings } = lint(raw, model);
    expect(errors.length).toBe(1);
    expect(errors[0]?.message).toContain("need 8 slots");
    expect(warnings.some((w) => w.message.includes("timeout too tight"))).toBe(true);
  });
});
