#!/usr/bin/env bun
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, extname, join, resolve } from "node:path";
import {
  bucketRange,
  evaluateChecks,
  fitReport,
  headline,
  runVariant,
  summarize,
  type CheckOutcome,
  type VariantRun,
} from "./metrics.ts";
import { buildModel, lint, ModelError, paramValues, parseRawModel, type RawModel, type Scalar } from "./model.ts";

const HERE = dirname(new URL(import.meta.url).pathname);

class UsageError extends Error {}

interface Args {
  command: string;
  model: string;
  flags: Map<string, string[]>;
}

const USAGE = `usage: bun flowsim.ts <command> <model.yaml|model.json> [options]

commands:
  validate                          check the model, every variant and its guardrails
  simulate  [--variant NAME]...     run baseline and variants (default: all), print checks and headline metrics
            [--set PARAM=VALUE]...  override parameters for this run; the result is compared with the run without them
            [--from HH:MM --to HH:MM] window for the headline metrics
            [--metrics M1,M2]       extra metrics to print
            [--out results.json]    write every metric of every run
  sweep     --param NAME=A..B[:STEP] | NAME=V1,V2,...  (repeatable)
            [--variant NAME] [--max-runs 200] [--top 15]
  calibrate [--max-runs 120]        fit params marked calibrate: true to the observed values
  render    --out page.html [--variant NAME]  write the interactive diagram and simulation page`;

function parseArgs(argv: string[]): Args {
  const [command, model, ...rest] = argv;
  if (!command || command === "--help" || command === "-h") throw new UsageError(USAGE);
  if (!model) throw new UsageError(`missing model path\n\n${USAGE}`);
  const flags = new Map<string, string[]>();
  for (let i = 0; i < rest.length; i++) {
    const flag = rest[i] ?? "";
    if (!flag.startsWith("--")) throw new UsageError(`unexpected argument "${flag}"`);
    const value = rest[i + 1];
    if (value === undefined || value.startsWith("--")) throw new UsageError(`${flag} needs a value`);
    flags.set(flag.slice(2), [...(flags.get(flag.slice(2)) ?? []), value]);
    i++;
  }
  return { command, model, flags };
}

function one(args: Args, name: string): string | null {
  return args.flags.get(name)?.at(-1) ?? null;
}

function parseScalar(text: string): Scalar {
  if (text === "true" || text === "false") return text === "true";
  const n = Number(text);
  return text.trim() !== "" && Number.isFinite(n) ? n : text;
}

function parseSets(args: Args): Record<string, Scalar> {
  const out: Record<string, Scalar> = {};
  for (const item of args.flags.get("set") ?? []) {
    const eq = item.indexOf("=");
    if (eq <= 0) throw new UsageError(`--set needs PARAM=VALUE, got "${item}"`);
    out[item.slice(0, eq)] = parseScalar(item.slice(eq + 1));
  }
  return out;
}

export function loadRaw(path: string): RawModel {
  const text = readFileSync(path, "utf8");
  const ext = extname(path).toLowerCase();
  const data: unknown = ext === ".yaml" || ext === ".yml" ? Bun.YAML.parse(text) : JSON.parse(text);
  return parseRawModel(data);
}

function round(value: number): number {
  return Number(value.toPrecision(4));
}

function changedParams(raw: RawModel, params: Record<string, Scalar>): Record<string, Scalar> {
  const out: Record<string, Scalar> = {};
  for (const [name, value] of Object.entries(params)) if (raw.params[name]?.value !== value) out[name] = value;
  return out;
}

function variantsOf(raw: RawModel, args: Args): string[] {
  const asked = args.flags.get("variant");
  return asked?.length ? asked : ["baseline", ...Object.keys(raw.variants)];
}

function commandValidate(raw: RawModel): number {
  const report: Record<string, { errors: string[]; warnings: string[] }> = {};
  let failed = false;
  for (const variant of ["baseline", ...Object.keys(raw.variants)]) {
    try {
      const model = buildModel(raw, paramValues(raw, variant));
      const { errors, warnings } = lint(raw, model);
      if (errors.length) failed = true;
      report[variant] = {
        errors: errors.map((issue) => `${issue.path}: ${issue.message}`),
        warnings: warnings.map((issue) => `${issue.path}: ${issue.message}`),
      };
    } catch (error) {
      if (!(error instanceof ModelError)) throw error;
      failed = true;
      report[variant] = { errors: error.issues.map((issue) => `${issue.path}: ${issue.message}`), warnings: [] };
    }
  }
  console.log(
    JSON.stringify(
      {
        ok: !failed,
        model: raw.name,
        params: Object.keys(raw.params).length,
        variants: Object.keys(raw.variants),
        checks: raw.checks.length,
        observed: raw.observed.length,
        report,
      },
      null,
      2,
    ),
  );
  return failed ? 1 : 0;
}

function describeRun(raw: RawModel, run: VariantRun, args: Args, reference: VariantRun | null) {
  const from = one(args, "from");
  const to = one(args, "to");
  const range = bucketRange(run.result, from, to);
  const metrics = summarize(run.result, range[0], range[1]);
  const checks = evaluateChecks(raw, run);
  const refChecks = reference ? evaluateChecks(raw, reference) : [];
  const extra: Record<string, number> = {};
  for (const metric of (one(args, "metrics") ?? "").split(",").filter(Boolean)) extra[metric] = round(metrics[metric] ?? 0);
  return {
    variant: run.variant,
    changed_params: changedParams(raw, run.params),
    events: run.result.events,
    wall_ms: run.result.wall_ms,
    truncated: run.result.truncated,
    warnings: run.warnings.map((issue) => `${issue.path}: ${issue.message}`),
    guardrail_errors: run.errors.map((issue) => `${issue.path}: ${issue.message}`),
    checks: checks.map((check: CheckOutcome, index) => ({
      check: check.label,
      value: round(check.value),
      pass: check.pass,
      ...(reference ? { without_set: round(refChecks[index]?.value ?? 0) } : {}),
    })),
    ...(Object.keys(extra).length ? { metrics: extra } : {}),
    headline: headline(run.result, metrics),
  };
}

function commandSimulate(raw: RawModel, args: Args): number {
  const sets = parseSets(args);
  const hasSets = Object.keys(sets).length > 0;
  const runs: Record<string, VariantRun> = {};
  const described = [];
  for (const variant of variantsOf(raw, args)) {
    const run = runVariant(raw, variant, sets);
    runs[variant] = run;
    const reference = hasSets ? runVariant(raw, variant) : null;
    described.push(describeRun(raw, run, args, reference));
  }
  const fit = hasSets ? null : fitReport(raw, runs);
  const out = one(args, "out");
  if (out) {
    const all: Record<string, Record<string, number>> = {};
    for (const [variant, run] of Object.entries(runs)) all[variant] = summarize(run.result);
    mkdirSync(dirname(resolve(out)), { recursive: true });
    writeFileSync(out, JSON.stringify({ model: raw.name, set: sets, metrics: all }, null, 2));
  }
  console.log(
    JSON.stringify(
      {
        model: raw.name,
        ...(hasSets ? { set: sets } : {}),
        runs: described,
        ...(fit && fit.rows.length
          ? {
              calibration: {
                score: round(fit.score),
                rows: fit.rows.map((row) => ({ ...row, simulated: round(row.simulated), rel_error: round(row.rel_error) })),
              },
            }
          : {}),
        ...(out ? { output: resolve(out) } : {}),
      },
      null,
      2,
    ),
  );
  return 0;
}

function parseAxis(raw: RawModel, text: string): { name: string; values: Scalar[] } {
  const eq = text.indexOf("=");
  if (eq <= 0) throw new UsageError(`--param needs NAME=A..B[:STEP] or NAME=V1,V2, got "${text}"`);
  const name = text.slice(0, eq);
  if (!(name in raw.params)) throw new UsageError(`unknown parameter "${name}"`);
  const spec = text.slice(eq + 1);
  const range = /^(-?[\d.]+)\.\.(-?[\d.]+)(?::([\d.]+))?$/.exec(spec);
  if (range) {
    const a = Number(range[1]);
    const b = Number(range[2]);
    const step = range[3] ? Number(range[3]) : raw.params[name]?.step ?? 1;
    if (step <= 0) throw new UsageError(`step must be positive in "${text}"`);
    const values: Scalar[] = [];
    for (let v = a; v <= b + 1e-9; v += step) values.push(Number(v.toPrecision(10)));
    return { name, values };
  }
  return { name, values: spec.split(",").map(parseScalar) };
}

function commandSweep(raw: RawModel, args: Args): number {
  const axes = (args.flags.get("param") ?? []).map((text) => parseAxis(raw, text));
  if (axes.length === 0) throw new UsageError("sweep needs at least one --param");
  const maxRuns = Number(one(args, "max-runs") ?? 200);
  const top = Number(one(args, "top") ?? 15);
  const total = axes.reduce((acc, axis) => acc * axis.values.length, 1);
  if (total > maxRuns) throw new UsageError(`the sweep has ${total} combinations, above --max-runs ${maxRuns}`);
  const variant = one(args, "variant") ?? "baseline";
  const rows = [];
  const combos: Record<string, Scalar>[] = [{}];
  for (const axis of axes) {
    const next: Record<string, Scalar>[] = [];
    for (const combo of combos) for (const value of axis.values) next.push({ ...combo, [axis.name]: value });
    combos.splice(0, combos.length, ...next);
  }
  for (const combo of combos) {
    const run = runVariant(raw, variant, combo);
    const checks = evaluateChecks(raw, run);
    const metrics = summarize(run.result);
    rows.push({
      params: combo,
      pass: checks.every((check) => check.pass) && run.errors.length === 0,
      failed_checks: checks.filter((check) => !check.pass).map((check) => `${check.label} (got ${round(check.value)})`),
      guardrail_errors: run.errors.map((issue) => issue.message),
      cost: round(metrics["total.cost"] ?? 0),
      checks: Object.fromEntries(checks.map((check) => [check.label, round(check.value)])),
    });
  }
  rows.sort((a, b) => Number(b.pass) - Number(a.pass) || a.failed_checks.length - b.failed_checks.length || a.cost - b.cost);
  console.log(
    JSON.stringify(
      { model: raw.name, variant, runs: rows.length, passing: rows.filter((row) => row.pass).length, best: rows.slice(0, top) },
      null,
      2,
    ),
  );
  return 0;
}

function commandCalibrate(raw: RawModel, args: Args): number {
  const tunable = Object.entries(raw.params).filter(([, spec]) => spec.calibrate && spec.range);
  if (tunable.length === 0) throw new UsageError("no parameter has calibrate: true and a range");
  if (raw.observed.length === 0) throw new UsageError("the model has no observed values to fit");
  const maxRuns = Number(one(args, "max-runs") ?? 120);
  const variants = [...new Set(raw.observed.map((obs) => obs.variant))];
  const evaluate = (values: Record<string, Scalar>) => {
    const runs: Record<string, VariantRun> = {};
    for (const variant of variants) runs[variant] = runVariant(raw, variant, values);
    return fitReport(raw, runs);
  };
  const perPass = Math.max(2, Math.floor((maxRuns / 2 / variants.length) ** (1 / tunable.length)));
  let best: Record<string, Scalar> = {};
  let bestScore = Infinity;
  let spans = tunable.map(([name, spec]) => ({ name, lo: spec.range?.[0] ?? 0, hi: spec.range?.[1] ?? 1, integer: Number.isInteger(spec.value) && (spec.step ?? 1) >= 1 }));
  let runs = 0;
  for (let pass = 0; pass < 2; pass++) {
    const grids = spans.map((span) => {
      const values = new Set<number>();
      for (let i = 0; i < perPass; i++) {
        const v = span.lo + ((span.hi - span.lo) * i) / (perPass - 1);
        values.add(span.integer ? Math.round(v) : Number(v.toPrecision(4)));
      }
      return { name: span.name, values: [...values] };
    });
    let combos: Record<string, Scalar>[] = [{}];
    for (const grid of grids) combos = combos.flatMap((combo) => grid.values.map((value) => ({ ...combo, [grid.name]: value })));
    for (const combo of combos) {
      const { score } = evaluate(combo);
      runs += variants.length;
      if (score < bestScore) {
        bestScore = score;
        best = combo;
      }
    }
    spans = spans.map((span) => {
      const center = Number(best[span.name] ?? span.lo);
      const half = (span.hi - span.lo) / (perPass - 1);
      const spec = raw.params[span.name]?.range ?? [span.lo, span.hi];
      return { ...span, lo: Math.max(spec[0], center - half), hi: Math.min(spec[1], center + half) };
    });
  }
  const before = evaluate({});
  const after = evaluate(best);
  const fmt = (rows: typeof after.rows) =>
    rows.map((row) => ({ metric: row.metric, variant: row.variant, observed: row.observed, simulated: round(row.simulated), rel_error: round(row.rel_error) }));
  console.log(
    JSON.stringify(
      {
        model: raw.name,
        runs,
        current: { params: Object.fromEntries(tunable.map(([name, spec]) => [name, spec.value])), score: round(before.score), rows: fmt(before.rows) },
        best: { params: best, score: round(after.score), rows: fmt(after.rows) },
        advice:
          after.score < 0.05
            ? "good fit: copy best.params into the model's param values"
            : after.score < 0.3
              ? "rough fit: copy best.params, and say which metrics the model still misses"
              : "poor fit: the model's structure or ranges do not explain the observations; fix the model before trusting what-ifs",
      },
      null,
      2,
    ),
  );
  return 0;
}

async function bundle(entry: string): Promise<string> {
  const result = await Bun.build({ entrypoints: [join(HERE, entry)], target: "browser", format: "iife", minify: true });
  if (!result.success) throw new Error(result.logs.map((log) => String(log)).join("\n"));
  const output = result.outputs[0];
  if (!output) throw new Error(`bundling ${entry} produced no output`);
  return output.text();
}

function scriptSafe(text: string): string {
  return text.replace(/<\/(script)/gi, "<\\/$1").replace(/<!--/g, "<\\!--");
}

async function commandRender(raw: RawModel, args: Args, modelPath: string): Promise<number> {
  const out = one(args, "out");
  if (!out) throw new UsageError("render needs --out page.html");
  const variant = one(args, "variant") ?? "baseline";
  paramValues(raw, variant);
  buildModel(raw, paramValues(raw, variant));
  const [app, worker] = await Promise.all([bundle("viewer.ts"), bundle("worker.ts")]);
  const template = readFileSync(join(HERE, "..", "assets", "viewer.html"), "utf8");
  const escapeHtml = (text: string) => text.replace(/[&<>"]/g, (ch) => `&${{ "&": "amp", "<": "lt", ">": "gt", '"': "quot" }[ch]};`);
  const data = { raw, variant, source: resolve(modelPath), rendered_at: new Date().toISOString() };
  const html = template
    .replace("__TITLE__", () => escapeHtml(raw.name))
    .replace("/*__DATA__*/null", () => scriptSafe(JSON.stringify(data)))
    .replace("/*__WORKER__*/\"\"", () => scriptSafe(JSON.stringify(worker)))
    .replace("/*__APP__*/", () => scriptSafe(app));
  mkdirSync(dirname(resolve(out)), { recursive: true });
  writeFileSync(out, html);
  console.log(JSON.stringify({ output: resolve(out), model: raw.name, variant, bytes: html.length }, null, 2));
  return 0;
}

async function main(argv: string[]): Promise<number> {
  try {
    const args = parseArgs(argv);
    const raw = loadRaw(args.model);
    switch (args.command) {
      case "validate":
        return commandValidate(raw);
      case "simulate":
        return commandSimulate(raw, args);
      case "sweep":
        return commandSweep(raw, args);
      case "calibrate":
        return commandCalibrate(raw, args);
      case "render":
        return await commandRender(raw, args, args.model);
      default:
        throw new UsageError(`unknown command "${args.command}"\n\n${USAGE}`);
    }
  } catch (error) {
    if (error instanceof UsageError) {
      console.error(error.message);
      return 2;
    }
    if (error instanceof ModelError) {
      console.error(JSON.stringify({ ok: false, errors: error.issues.map((issue) => `${issue.path}: ${issue.message}`) }, null, 2));
      return 1;
    }
    console.error(error instanceof Error ? error.message : String(error));
    return 1;
  }
}

if (import.meta.main) process.exit(await main(process.argv.slice(2)));
