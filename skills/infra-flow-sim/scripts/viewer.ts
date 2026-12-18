import type { SimResult } from "./engine.ts";
import { fitReport, summarize, type CheckOutcome, type Metrics, type VariantRun } from "./metrics.ts";
import { buildModel, paramValues, type Edge, type Model, type ModelNode, type ParamSpec, type RawModel, type Scalar } from "./model.ts";
import { execute, type RunRequest, type RunResponse } from "./worker.ts";

declare const FLOWSIM_DATA: { raw: RawModel; variant: string; source: string; rendered_at: string };
declare const FLOWSIM_WORKER: string;

interface Run {
  result: SimResult;
  checks: CheckOutcome[];
  warnings: string[];
  errors: string[];
  model: Model;
  params: Record<string, Scalar>;
}

const SVG = "http://www.w3.org/2000/svg";
const SERIES = ["--s1", "--s2", "--s3", "--s4", "--s5", "--s6", "--s7", "--s8"];
const NODE_W = 190;
const NODE_H = 78;
const GAP_X = 124;
const GROUP_GAP = 56;
const GAP_Y = 30;
const PAD = 24;

const raw = FLOWSIM_DATA.raw;
const state = {
  variant: FLOWSIM_DATA.variant,
  overrides: {} as Record<string, Scalar>,
  run: null as Run | null,
  reference: null as Run | null,
  referenceVariant: "",
  bucket: -1,
  playing: 0 as number,
  requestId: 0,
};

const byId = <T extends HTMLElement>(id: string): T => {
  const el = document.getElementById(id);
  if (!el) throw new Error(`missing #${id}`);
  return el as T;
};

function el<K extends keyof HTMLElementTagNameMap>(tag: K, attrs: Record<string, string> = {}, text?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function svg<K extends keyof SVGElementTagNameMap>(tag: K, attrs: Record<string, string | number> = {}, text?: string): SVGElementTagNameMap[K] {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  if (text !== undefined) node.textContent = text;
  return node;
}

function fmt(value: number): string {
  if (!Number.isFinite(value)) return "–";
  const abs = Math.abs(value);
  if (abs >= 1e6) return `${(value / 1e6).toFixed(abs >= 1e7 ? 0 : 1)}M`;
  if (abs >= 1e4) return `${(value / 1e3).toFixed(abs >= 1e5 ? 0 : 1)}k`;
  if (abs >= 100 || Number.isInteger(value)) return Math.round(value).toLocaleString("en-US");
  if (abs >= 1) return value.toFixed(2).replace(/\.?0+$/, "");
  if (abs === 0) return "0";
  return value.toPrecision(2);
}

function fmtSec(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "–";
  if (value < 1) return `${Math.round(value * 1000)}ms`;
  if (value < 120) return `${value.toFixed(value < 10 ? 2 : 1)}s`;
  return `${(value / 60).toFixed(1)}min`;
}

function fmtPct(value: number): string {
  if (value === 0) return "0%";
  if (value < 0.001) return "<0.1%";
  return `${(value * 100).toFixed(value < 0.1 ? 1 : 0)}%`;
}

function bucketTime(result: SimResult, b: number): string {
  const d = new Date(result.start_ms + b * result.bucket_s * 1000);
  return `${d.toISOString().slice(11, 16)}Z`;
}

function slotColor(index: number): string {
  const slot = SERIES[index];
  return slot ? `var(${slot})` : "var(--ink-2)";
}

function currentParams(): Record<string, Scalar> {
  return paramValues(raw, state.variant, state.overrides);
}

function setStatus(text: string, busy: boolean): void {
  const status = byId("status");
  status.textContent = text;
  status.className = busy ? "busy" : "";
}

let worker: Worker | null = null;
const pending = new Map<number, (response: RunResponse) => void>();
const requests = new Map<number, RunRequest>();

function startWorker(): void {
  if (location.hash.includes("noworker")) return;
  try {
    const url = URL.createObjectURL(new Blob([FLOWSIM_WORKER], { type: "text/javascript" }));
    worker = new Worker(url);
    worker.onmessage = (event: MessageEvent<RunResponse>) => {
      const resolve = pending.get(event.data.id);
      pending.delete(event.data.id);
      requests.delete(event.data.id);
      resolve?.(event.data);
    };
    worker.onerror = (event: ErrorEvent) => {
      console.error(`simulation worker failed, running on the page instead: ${event.message}`);
      event.preventDefault();
      worker?.terminate();
      worker = null;
      const stuck = [...pending.entries()];
      pending.clear();
      for (const [id, resolve] of stuck) {
        const request = requests.get(id);
        if (request) resolve(execute(request));
      }
    };
  } catch {
    worker = null;
  }
}

function runRemote(variant: string, overrides: Record<string, Scalar>): Promise<RunResponse> {
  const request: RunRequest = { id: ++state.requestId, raw, variant, overrides };
  if (!worker) {
    return new Promise((resolve) => setTimeout(() => resolve(execute(request)), 10));
  }
  return new Promise((resolve) => {
    pending.set(request.id, resolve);
    requests.set(request.id, request);
    worker?.postMessage(request);
  });
}

function toRun(response: RunResponse, variant: string, overrides: Record<string, Scalar>): Run | string {
  if (!response.ok) return response.error;
  const params = paramValues(raw, variant, overrides);
  return {
    result: response.result,
    checks: response.checks,
    warnings: response.warnings.map((issue) => `${issue.path}: ${issue.message}`),
    errors: response.errors.map((issue) => `${issue.path}: ${issue.message}`),
    model: buildModel(raw, params),
    params,
  };
}

let latest = 0;
async function simulate(): Promise<void> {
  const ticket = ++latest;
  const variant = state.variant;
  const overrides = { ...state.overrides };
  const hasOverrides = Object.keys(overrides).length > 0;
  setStatus("simulating…", true);
  const t0 = performance.now();
  const main = await runRemote(variant, overrides);
  if (ticket !== latest) return;
  const run = toRun(main, variant, overrides);
  if (typeof run === "string") {
    setStatus("model error", false);
    renderNotes([], [run]);
    return;
  }
  state.run = run;
  if (!hasOverrides) state.reference = null;
  else if (!state.reference || state.referenceVariant !== variant) {
    const ref = await runRemote(variant, {});
    if (ticket !== latest) return;
    const refRun = toRun(ref, variant, {});
    state.reference = typeof refRun === "string" ? null : refRun;
    state.referenceVariant = variant;
  }
  const seconds = ((performance.now() - t0) / 1000).toFixed(1);
  setStatus(
    `${fmt(run.result.events)} events · ${seconds}s${run.result.truncated ? " · truncated at the event cap" : ""}`,
    false,
  );
  byId<HTMLInputElement>("scrub").max = String(run.result.buckets - 1);
  renderAll();
}

let debounce = 0;
function scheduleSimulate(): void {
  clearTimeout(debounce);
  debounce = window.setTimeout(() => void simulate(), 220);
}

function paramControl(name: string, spec: ParamSpec): HTMLElement {
  const wrap = el("div", { class: "param" });
  const row = el("div", { class: "row" });
  const label = el("label", { class: "name", for: `p-${name}` }, spec.label ?? name);
  const value = el("span", { class: "value" });
  row.append(label, value);
  wrap.append(row);
  const current = (): Scalar => currentParams()[name] ?? spec.value;
  const variantValue = (): Scalar => paramValues(raw, state.variant)[name] ?? spec.value;
  const show = (): void => {
    const v = current();
    value.textContent = `${typeof v === "number" ? fmt(v) : String(v)}${spec.unit && typeof v === "number" ? ` ${spec.unit}` : ""}`;
    wrap.classList.toggle("changed", name in state.overrides);
  };
  const commit = (v: Scalar): void => {
    if (v === variantValue()) delete state.overrides[name];
    else state.overrides[name] = v;
    show();
    scheduleSimulate();
  };
  let control: HTMLInputElement | HTMLSelectElement;
  if (spec.options) {
    const select = el("select", { id: `p-${name}` });
    for (const option of spec.options) select.append(el("option", { value: JSON.stringify(option) }, String(option)));
    select.value = JSON.stringify(current());
    select.addEventListener("change", () => commit(JSON.parse(select.value) as Scalar));
    control = select;
  } else if (typeof spec.value === "boolean") {
    const box = el("input", { id: `p-${name}`, type: "checkbox" });
    box.checked = Boolean(current());
    box.addEventListener("change", () => commit(box.checked));
    control = box;
  } else if (spec.range) {
    const [min, max] = spec.range;
    const step = spec.step ?? (Number.isInteger(spec.value) && Number.isInteger(min) && Number.isInteger(max) ? 1 : (max - min) / 100);
    const range = el("input", { id: `p-${name}`, type: "range", min: String(min), max: String(max), step: String(step) });
    range.value = String(current());
    range.addEventListener("input", () => commit(Number(range.value)));
    control = range;
  } else {
    const input = el("input", { id: `p-${name}`, type: "number" });
    input.value = String(current());
    input.addEventListener("change", () => commit(Number(input.value)));
    control = input;
  }
  control.dataset.param = name;
  wrap.append(control);
  if (spec.source) wrap.append(el("div", { class: `src${spec.source.toLowerCase().startsWith("assumed") ? " assumed" : ""}` }, spec.source));
  show();
  return wrap;
}

function renderParams(): void {
  const aside = byId("params");
  aside.replaceChildren();
  const groups = new Map<string, [string, ParamSpec][]>();
  for (const [name, spec] of Object.entries(raw.params)) {
    const group = spec.group ?? "Parameters";
    groups.set(group, [...(groups.get(group) ?? []), [name, spec]]);
  }
  for (const [group, params] of groups) {
    const fieldset = el("fieldset");
    fieldset.append(el("legend", {}, group));
    for (const [name, spec] of params) fieldset.append(paramControl(name, spec));
    aside.append(fieldset);
  }
}

interface Placed {
  node: ModelNode;
  x: number;
  y: number;
}

function components(model: Model): ModelNode[][] {
  const parent = new Map<string, string>(model.nodes.map((node) => [node.id, node.id]));
  const find = (id: string): string => {
    let root = id;
    while (parent.get(root) !== root) root = parent.get(root) ?? root;
    parent.set(id, root);
    return root;
  };
  for (const edge of model.edges) parent.set(find(edge.from), find(edge.to));
  const groups = new Map<string, ModelNode[]>();
  for (const node of model.nodes) groups.set(find(node.id), [...(groups.get(find(node.id)) ?? []), node]);
  return [...groups.values()];
}

function layoutGroup(nodes: ModelNode[], edges: Edge[], top: number, placed: Map<string, Placed>): { width: number; height: number } {
  const ids = nodes.map((node) => node.id);
  const inGroup = new Set(ids);
  const local = edges.filter((edge) => inGroup.has(edge.from) && inGroup.has(edge.to));
  const preds = new Map<string, string[]>(ids.map((id) => [id, []]));
  for (const edge of local) preds.get(edge.to)?.push(edge.from);
  const layer = new Map<string, number>(ids.map((id) => [id, 0]));
  for (let pass = 0; pass < ids.length; pass++) {
    let changed = false;
    for (const edge of local) {
      const next = (layer.get(edge.from) ?? 0) + 1;
      if (next > (layer.get(edge.to) ?? 0) && next < ids.length) {
        layer.set(edge.to, next);
        changed = true;
      }
    }
    if (!changed) break;
  }
  const layers: string[][] = [];
  for (const id of ids) (layers[layer.get(id) ?? 0] ??= []).push(id);
  const order = new Map<string, number>();
  for (const list of layers) list?.forEach((id, i) => order.set(id, i));
  for (let sweep = 0; sweep < 6; sweep++) {
    for (const list of layers) {
      if (!list) continue;
      const score = (id: string): number => {
        const ps = preds.get(id) ?? [];
        return ps.length ? ps.reduce((acc, p) => acc + (order.get(p) ?? 0), 0) / ps.length : (order.get(id) ?? 0);
      };
      list.sort((a, b) => score(a) - score(b));
      list.forEach((id, i) => order.set(id, i));
    }
  }
  const tallest = Math.max(...layers.map((list) => list?.length ?? 0));
  const height = tallest * NODE_H + (tallest - 1) * GAP_Y;
  layers.forEach((list, l) => {
    if (!list) return;
    const column = list.length * NODE_H + (list.length - 1) * GAP_Y;
    list.forEach((id, i) => {
      const node = nodes.find((n) => n.id === id);
      if (node) placed.set(id, { node, x: PAD + l * (NODE_W + GAP_X), y: top + (height - column) / 2 + i * (NODE_H + GAP_Y) });
    });
  });
  return { width: layers.length * NODE_W + (layers.length - 1) * GAP_X, height };
}

function layout(model: Model): { placed: Map<string, Placed>; width: number; height: number } {
  const placed = new Map<string, Placed>();
  let top = PAD;
  let width = 0;
  for (const group of components(model)) {
    const size = layoutGroup(group, model.edges, top, placed);
    width = Math.max(width, size.width);
    top += size.height + GROUP_GAP;
  }
  return { placed, width: width + PAD * 2, height: top - GROUP_GAP + PAD + 24 };
}

function rangeOf(result: SimResult): [number, number] {
  return state.bucket < 0 ? [0, result.buckets] : [state.bucket, state.bucket + 1];
}

function nodeDrops(m: Metrics, id: string): { total: number; top: string } {
  let total = 0;
  let top = "";
  let topValue = 0;
  for (const [key, value] of Object.entries(m)) {
    if (!key.startsWith(`${id}.`) || value <= 0) continue;
    const name = key.slice(id.length + 1);
    const reason = name.startsWith("rejected.") ? name.slice(9) : ["lost", "expired", "dlq", "publish_lost"].includes(name) ? name : null;
    if (reason === null) continue;
    total += value;
    if (value > topValue) {
      topValue = value;
      top = reason;
    }
  }
  return { total, top };
}

function nodeLines(node: ModelNode, m: Metrics, seconds: number): string[] {
  const id = node.id;
  const v = (k: string): number => m[`${id}.${k}`] ?? 0;
  if (node.type === "source") return [`${fmt(v("arrivals") / seconds)}/s offered`, `p95 end-to-end ${fmtSec(v("latency.p95"))}`];
  if (node.type === "stream") return [`${fmt(v("published") / seconds)}/s in`, `lag max ${fmt(v("lag.max"))}`];
  if (node.type === "consumer") return [`${fmt(v("delivered") / seconds)}/s delivered`, `lag ${fmt(v("lag.max"))} · fresh p95 ${fmtSec(v("freshness.p95"))}`];
  const capacity = typeof node.concurrency === "number" ? `${node.concurrency}` : `≤${node.concurrency.max} (limit ${fmt(v("limit.mean"))})`;
  return [`${fmt(v("pods.max"))}×${capacity} · ${fmt(v("arrivals") / seconds)}/s`, `p95 ${fmtSec(v("latency.p95"))} · queue ${fmt(v("queue.max"))}`];
}

function edgePath(a: Placed, b: Placed): string {
  const x1 = a.x + NODE_W;
  const y1 = a.y + NODE_H / 2;
  const x2 = b.x;
  const y2 = b.y + NODE_H / 2;
  if (x2 <= x1) {
    const lift = Math.min(a.y, b.y) - 18;
    return `M${a.x + NODE_W / 2},${a.y} C${a.x + NODE_W / 2},${lift} ${b.x + NODE_W / 2},${lift} ${b.x + NODE_W / 2},${b.y}`;
  }
  const mid = (x1 + x2) / 2;
  return `M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`;
}

function particles(group: SVGGElement, path: string, rate: number, cls: string): void {
  if (rate <= 0) return;
  const count = Math.max(1, Math.min(7, Math.round(Math.log10(rate + 1) * 3)));
  const dur = Math.max(0.9, 3.2 - Math.log10(rate + 1));
  for (let i = 0; i < count; i++) {
    const dot = svg("circle", { r: cls === "drop" ? 2.6 : 2.4, class: cls });
    const motion = svg("animateMotion", { dur: `${dur}s`, repeatCount: "indefinite", begin: `${(-dur * i) / count}s`, path });
    dot.append(motion);
    group.append(dot);
  }
}

function edgeLabel(edge: Edge, m: Metrics, seconds: number): string[] {
  const calls = m[`${edge.id}.calls`] ?? 0;
  const failed = m[`${edge.id}.failed`] ?? 0;
  if (edge.mode === "subscribe") return [];
  const first = `${fmt(calls / seconds)}/s${edge.p < 1 ? ` · p=${edge.p}` : ""}`;
  const retries = m[`${edge.id}.retries`] ?? 0;
  const second = [calls > 0 && failed > 0 ? `${fmtPct(failed / calls)} fail` : "", retries > 0 ? `${fmt(retries)} retries` : ""]
    .filter(Boolean)
    .join(" · ");
  return second ? [first, second] : [first];
}

function renderDiagram(run: Run): void {
  const { model, result } = run;
  const [b0, b1] = rangeOf(result);
  const m = summarize(result, b0, b1);
  const seconds = Math.max(1, (b1 - b0) * result.bucket_s);
  const { placed, width, height } = layout(model);
  const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, width: "100%", style: `max-width:${width}px`, role: "img", "aria-label": `Architecture diagram of ${model.name}` });
  const defs = svg("defs");
  const marker = svg("marker", { id: "arrow", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" });
  marker.append(svg("path", { d: "M0,0 L10,5 L0,10 z", fill: "var(--axis)" }));
  defs.append(marker);
  root.append(defs);
  const edgeLayer = svg("g");
  const nodeLayer = svg("g");
  root.append(edgeLayer, nodeLayer);
  for (const edge of model.edges) {
    const a = placed.get(edge.from);
    const b = placed.get(edge.to);
    if (!a || !b) continue;
    const d = edgePath(a, b);
    const calls = edge.mode === "subscribe" ? (m[`${edge.to}.records_in`] ?? 0) : (m[`${edge.id}.calls`] ?? 0);
    const rate = calls / seconds;
    const widthPx = 1.2 + Math.min(5, Math.log10(rate + 1) * 1.6);
    const path = svg("path", { d, class: `edge${edge.mode === "call" ? "" : " async"}`, "stroke-width": widthPx, "marker-end": "url(#arrow)" });
    const title = svg("title", {}, `${edge.from} → ${edge.to} (${edge.mode})`);
    path.append(title);
    edgeLayer.append(path);
    particles(edgeLayer, d, rate, "particle");
    const lines = edgeLabel(edge, m, seconds);
    if (lines.length) {
      const lx = (a.x + NODE_W + b.x) / 2;
      const ly = (a.y + b.y) / 2 + NODE_H / 2 - 8 - (lines.length - 1) * 12;
      const label = svg("text", { x: lx, y: ly, "text-anchor": "middle", class: "edge-label" });
      lines.forEach((line, i) => label.append(svg("tspan", { x: lx, dy: i ? 12 : 0 }, line)));
      edgeLayer.append(label);
    }
  }
  for (const { node, x, y } of placed.values()) {
    const g = svg("g", { transform: `translate(${x},${y})`, tabindex: 0 });
    g.append(svg("rect", { width: NODE_W, height: NODE_H, rx: 9, class: `node-box${node.enabled ? "" : " disabled"}` }));
    g.append(svg("text", { x: 12, y: 16, class: "node-kind" }, `${node.kind}${node.enabled ? "" : " · off"}`));
    const label = node.label.length > 26 ? `${node.label.slice(0, 25)}…` : node.label;
    g.append(svg("text", { x: 12, y: 33, class: "node-label" }, label));
    const lines = nodeLines(node, m, seconds);
    lines.forEach((line, i) => g.append(svg("text", { x: 12, y: 49 + i * 13, class: "node-stat" }, line)));
    if (node.type === "service") {
      const util = m[`${node.id}.utilization.mean`] ?? 0;
      const steps = ["--seq-1", "--seq-2", "--seq-3", "--seq-4", "--seq-5"];
      const step = steps[Math.min(4, Math.floor(util * 5))] ?? "--seq-1";
      g.append(svg("rect", { x: 12, y: NODE_H - 6, width: NODE_W - 24, height: 3, rx: 1.5, class: "meter-bg" }));
      g.append(svg("rect", { x: 12, y: NODE_H - 6, width: Math.max(1, (NODE_W - 24) * util), height: 3, rx: 1.5, fill: `var(${step})` }));
    }
    const drops = nodeDrops(m, node.id);
    if (drops.total > 0) {
      const text = `⚠ ${fmt(drops.total)} ${drops.top}`;
      const w = Math.min(NODE_W - 20, 12 + text.length * 6);
      g.append(svg("rect", { x: NODE_W - w - 6, y: -9, width: w, height: 17, rx: 8.5, class: "badge-bg" }));
      g.append(svg("text", { x: NODE_W - w / 2 - 6, y: 3, "text-anchor": "middle", class: "badge-text" }, text));
      const dropPath = `M${x + NODE_W / 2},${y + NODE_H} l0,22`;
      particles(edgeLayer, dropPath, drops.total / seconds, "drop");
    }
    g.append(svg("title", {}, `${node.label} (${node.id})\n${lines.join("\n")}`));
    nodeLayer.append(g);
  }
  byId("diagram").replaceChildren(root);
  byId("when").textContent =
    state.bucket < 0
      ? `whole window · ${bucketTime(result, 0)}–${bucketTime(result, result.buckets)}`
      : `${bucketTime(result, state.bucket)}–${bucketTime(result, state.bucket + 1)}`;
}

function renderNotes(warnings: string[], errors: string[]): void {
  const box = byId("notes");
  box.replaceChildren();
  if (!warnings.length && !errors.length) return;
  const list = el("ul", { class: "notes" });
  for (const error of errors) list.append(el("li", { class: "error" }, error));
  for (const warning of warnings) list.append(el("li", {}, warning));
  box.append(list);
}

function deltaCell(value: number, reference: number | null, lowerIsBetter: boolean, format: (v: number) => string): HTMLTableCellElement {
  const td = el("td", { class: "num" }, format(value));
  if (reference !== null && Math.abs(value - reference) > 1e-9) {
    const better = lowerIsBetter ? value < reference : value > reference;
    const span = el("span", { class: better ? "delta-better" : "delta-worse" }, ` (${format(reference)})`);
    td.append(span);
  }
  return td;
}

function renderChecks(run: Run): void {
  const box = byId("checks");
  if (!run.checks.length) {
    box.replaceChildren(el("p", { class: "empty" }, "The model has no checks."));
    return;
  }
  const table = el("table");
  const head = el("tr");
  for (const h of ["Check", "Window", "Value", "Result"]) head.append(el("th", h === "Value" ? { class: "num" } : {}, h));
  table.append(head);
  run.checks.forEach((check, i) => {
    const tr = el("tr");
    tr.append(el("td", {}, check.label));
    tr.append(el("td", {}, check.from || check.to ? `${check.from ?? "start"}–${check.to ?? "end"}` : "whole window"));
    const ref = state.reference?.checks[i]?.value ?? null;
    const lower = check.op === "<" || check.op === "<=" || check.op === "==";
    tr.append(deltaCell(check.value, ref, lower, fmt));
    const td = el("td");
    td.append(el("span", { class: `pill ${check.pass ? "pass" : "fail"}` }, check.pass ? "✓ Pass" : "✕ Fail"));
    tr.append(td);
    table.append(tr);
  });
  const note = state.reference ? el("p", { class: "empty" }, "Values in brackets are the selected variant without your parameter changes.") : null;
  box.replaceChildren(table, ...(note ? [note] : []));
}

function renderFit(run: Run): void {
  const card = byId("fit-card");
  const relevant = raw.observed.filter((obs) => obs.variant === state.variant);
  if (!relevant.length) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  const fake: VariantRun = { variant: state.variant, params: run.params, model: run.model, result: run.result, warnings: [], errors: [] };
  const { rows, score } = fitReport({ ...raw, observed: relevant }, { [state.variant]: fake });
  const table = el("table");
  const head = el("tr");
  for (const h of ["Observed metric", "Observed", "Simulated", "Error"]) head.append(el("th", h === "Observed metric" ? {} : { class: "num" }, h));
  table.append(head);
  for (const row of rows) {
    const tr = el("tr");
    const name = el("td", {}, row.note || row.metric);
    name.title = row.metric;
    tr.append(name, el("td", { class: "num" }, fmt(row.observed)), el("td", { class: "num" }, fmt(row.simulated)));
    tr.append(el("td", { class: `num ${Math.abs(row.rel_error) > 0.25 ? "delta-worse" : "delta-better"}` }, `${row.rel_error >= 0 ? "+" : ""}${(row.rel_error * 100).toFixed(0)}%`));
    table.append(tr);
  }
  const verdict = score < 0.05 ? "Good fit." : score < 0.3 ? "Rough fit: read what-ifs as directional." : "Poor fit: the model does not yet explain the observations.";
  byId("fit").replaceChildren(table, el("p", { class: "empty" }, `${verdict} Score ${score.toFixed(3)} (sum of weighted squared relative errors).`));
}

interface ChartSeries {
  id: string;
  name: string;
  values: number[];
}

const tooltip = (): HTMLElement => byId("tooltip");

function lineChart(title: string, sub: string, series: ChartSeries[], result: SimResult, format: (v: number) => string): HTMLElement | null {
  const color = new Map(series.map((s, i) => [s.id, slotColor(i)]));
  const entityColor = (id: string): string => color.get(id) ?? "var(--ink-2)";
  const visible = series.filter((s) => s.values.some((v) => v > 0));
  if (!visible.length) return null;
  visible.sort((a, b) => Math.max(...b.values) - Math.max(...a.values));
  const shown = visible.slice(0, 8);
  const card = el("div", { class: "chart" });
  card.append(el("h3", {}, title), el("div", { class: "sub" }, sub + (visible.length > shown.length ? ` · ${visible.length - shown.length} more in the table` : "")));
  const W = 460;
  const H = 170;
  const L = 46;
  const R = 10;
  const T = 8;
  const B = 22;
  const n = result.buckets;
  const max = Math.max(...shown.flatMap((s) => s.values)) * 1.08 || 1;
  const x = (i: number): number => L + ((W - L - R) * (i + 0.5)) / n;
  const y = (v: number): number => T + (H - T - B) * (1 - v / max);
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img", "aria-label": title });
  for (let k = 0; k <= 3; k++) {
    const v = (max / 1.08) * (k / 3);
    root.append(svg("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: "gridline" }));
    root.append(svg("text", { x: L - 6, y: y(v) + 3, "text-anchor": "end", class: "axis-text" }, format(v)));
  }
  const ticks = Math.min(6, n);
  for (let k = 0; k < ticks; k++) {
    const i = Math.round((k * (n - 1)) / Math.max(1, ticks - 1));
    root.append(svg("text", { x: x(i), y: H - 6, "text-anchor": "middle", class: "axis-text" }, bucketTime(result, i)));
  }
  for (const s of shown) {
    const d = s.values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
    root.append(svg("path", { d, fill: "none", stroke: entityColor(s.id), "stroke-width": 2, "stroke-linejoin": "round" }));
  }
  if (state.bucket >= 0) root.append(svg("line", { x1: x(state.bucket), x2: x(state.bucket), y1: T, y2: H - B, class: "cursor" }));
  const hover = svg("line", { y1: T, y2: H - B, class: "hover-line", visibility: "hidden" });
  root.append(hover);
  const hit = svg("rect", { x: L, y: 0, width: W - L - R, height: H - B, fill: "transparent", tabindex: 0 });
  const pick = (clientX: number): number => {
    const box = root.getBoundingClientRect();
    const px = ((clientX - box.left) / box.width) * W;
    return Math.max(0, Math.min(n - 1, Math.floor(((px - L) / (W - L - R)) * n)));
  };
  const show = (i: number, cx: number, cy: number): void => {
    hover.setAttribute("x1", String(x(i)));
    hover.setAttribute("x2", String(x(i)));
    hover.setAttribute("visibility", "visible");
    const tip = tooltip();
    tip.replaceChildren(el("div", { class: "t" }, `${bucketTime(result, i)}–${bucketTime(result, i + 1)}`));
    for (const s of [...shown].sort((a, b) => (b.values[i] ?? 0) - (a.values[i] ?? 0))) {
      const row = el("div", { class: "r" });
      const key = el("i");
      key.style.setProperty("--c", entityColor(s.id));
      row.append(key, el("b", {}, format(s.values[i] ?? 0)), el("span", {}, s.name));
      tip.append(row);
    }
    tip.style.display = "block";
    tip.style.left = `${Math.min(window.innerWidth - 330, cx + 14)}px`;
    tip.style.top = `${cy + 14}px`;
  };
  hit.addEventListener("pointermove", (event) => show(pick(event.clientX), event.clientX, event.clientY));
  hit.addEventListener("pointerleave", () => {
    hover.setAttribute("visibility", "hidden");
    tooltip().style.display = "none";
  });
  hit.addEventListener("click", (event) => setBucket(pick(event.clientX)));
  root.append(hit);
  card.append(root);
  const legend = el("div", { class: "legend" });
  for (const s of shown) {
    const item = el("span", {}, s.name);
    item.style.setProperty("--c", entityColor(s.id));
    legend.append(item);
  }
  card.append(legend);
  return card;
}

function renderCharts(run: Run): void {
  const { result, model } = run;
  const buckets: Metrics[] = [];
  for (let b = 0; b < result.buckets; b++) buckets.push(summarize(result, b, b + 1));
  const series = (nodes: ModelNode[], fn: (m: Metrics, id: string) => number): ChartSeries[] =>
    nodes.map((node) => ({ id: node.id, name: node.label, values: buckets.map((m) => fn(m, node.id)) }));
  const sources = model.nodes.filter((node) => node.type === "source");
  const services = model.nodes.filter((node) => node.type === "service");
  const adaptive = services.filter((node) => node.type === "service" && typeof node.concurrency !== "number");
  const scaled = services.filter((node) => node.type === "service" && node.autoscale);
  const flows = model.nodes.filter((node) => node.type === "consumer" || node.type === "stream");
  const minutes = result.bucket_s / 60;
  const charts = [
    lineChart("Offered traffic", "requests per second", series(sources, (m, id) => m[`${id}.rate.mean`] ?? 0), result, fmt),
    lineChart(
      "Rejected, failed or lost",
      `per ${minutes}-minute bucket`,
      series(
        model.nodes.filter((node) => buckets.some((m) => nodeDrops(m, node.id).total > 0)),
        (m, id) => nodeDrops(m, id).total,
      ),
      result,
      fmt,
    ),
    lineChart("Latency p95", "time in the component, queue included", series(services, (m, id) => m[`${id}.latency.p95`] ?? 0), result, fmtSec),
    lineChart("Queue depth", "max waiting requests across pods", series(services, (m, id) => m[`${id}.queue.max`] ?? 0), result, fmt),
    lineChart("Adaptive concurrency limit", "mean per pod", series(adaptive, (m, id) => m[`${id}.limit.mean`] ?? 0), result, fmt),
    lineChart("Pods / replicas", "active, autoscaled", series(scaled, (m, id) => m[`${id}.pods.max`] ?? 0), result, fmt),
    lineChart("Stream lag", "records waiting", series(flows, (m, id) => m[`${id}.lag.max`] ?? 0), result, fmt),
    lineChart("Freshness p95", "publish to delivered", series(flows, (m, id) => m[`${id}.freshness.p95`] ?? 0), result, fmtSec),
  ].filter((chart): chart is HTMLElement => chart !== null);
  byId("charts").replaceChildren(...charts);
}

function renderTable(run: Run): void {
  const { result, model } = run;
  const [b0, b1] = rangeOf(result);
  const m = summarize(result, b0, b1);
  const ref = state.reference ? summarize(state.reference.result, b0, b1) : null;
  const table = el("table");
  const cols = ["Component", "Arrivals", "Completed", "Rejected / lost", "Top reason", "p50", "p95", "p99", "Queue max", "Util", "Pods", "Lag max"];
  const head = el("tr");
  cols.forEach((c, i) => head.append(el("th", i > 0 && i !== 4 ? { class: "num" } : {}, c)));
  table.append(head);
  for (const node of model.nodes) {
    const id = node.id;
    const v = (k: string): number => m[`${id}.${k}`] ?? 0;
    const r = (k: string): number | null => (ref ? (ref[`${id}.${k}`] ?? 0) : null);
    const drops = nodeDrops(m, id);
    const refDrops = ref ? nodeDrops(ref, id).total : null;
    const tr = el("tr");
    const name = el("td", {}, node.label);
    name.title = id;
    tr.append(name);
    tr.append(el("td", { class: "num" }, fmt(v("arrivals") || v("published") || v("records_in"))));
    tr.append(el("td", { class: "num" }, node.type === "stream" ? "–" : fmt(v("completed") || v("delivered"))));
    tr.append(deltaCell(drops.total, refDrops, true, fmt));
    tr.append(el("td", {}, drops.top || "–"));
    tr.append(el("td", { class: "num" }, fmtSec(v("latency.p50") || v("freshness.p50"))));
    tr.append(deltaCell(v("latency.p95") || v("freshness.p95"), r("latency.p95") ?? r("freshness.p95"), true, fmtSec));
    tr.append(el("td", { class: "num" }, fmtSec(v("latency.p99") || v("freshness.p99"))));
    tr.append(el("td", { class: "num" }, node.type === "service" ? fmt(v("queue.max")) : "–"));
    tr.append(el("td", { class: "num" }, node.type === "service" ? fmtPct(v("utilization.mean")) : "–"));
    tr.append(el("td", { class: "num" }, node.type === "service" || node.type === "consumer" ? fmt(v("pods.max")) : "–"));
    tr.append(el("td", { class: "num" }, node.type === "stream" || node.type === "consumer" ? fmt(v("lag.max")) : "–"));
    table.append(tr);
  }
  const total = el("p", { class: "empty" }, `Compute cost in this range: $${(m["total.cost"] ?? 0).toFixed(2)}.`);
  byId("table").replaceChildren(table, total);
}

function renderAll(): void {
  const run = state.run;
  if (!run) return;
  renderNotes(run.warnings, run.errors);
  renderDiagram(run);
  renderChecks(run);
  renderFit(run);
  renderCharts(run);
  renderTable(run);
}

function setBucket(b: number): void {
  state.bucket = b;
  byId<HTMLInputElement>("scrub").value = String(b);
  if (state.run) {
    renderDiagram(state.run);
    renderCharts(state.run);
    renderTable(state.run);
  }
}

function variantYaml(): string {
  const merged = { ...(raw.variants[state.variant]?.params ?? {}), ...state.overrides };
  const body = Object.entries(merged)
    .map(([k, v]) => `${k}: ${typeof v === "string" ? JSON.stringify(v) : String(v)}`)
    .join(", ");
  const base = state.variant === "baseline" ? "baseline" : `variant ${state.variant}`;
  return `  my_variant:\n    description: "From the page: ${base} with ${Object.keys(state.overrides).join(", ") || "no changes"}"\n    params: { ${body} }\n`;
}

function setup(): void {
  byId("title").textContent = raw.name;
  byId("desc").textContent = raw.description;
  const start = new Date(raw.window.start_ms).toISOString().replace(".000Z", "Z");
  byId("meta").textContent = `Window ${start}, ${raw.window.hours}h, seed ${raw.window.seed} · model ${FLOWSIM_DATA.source} · rendered ${FLOWSIM_DATA.rendered_at}`;
  const select = byId<HTMLSelectElement>("variant");
  select.append(el("option", { value: "baseline" }, "baseline"));
  for (const [name, variant] of Object.entries(raw.variants)) {
    select.append(el("option", { value: name }, variant.description ? `${name}: ${variant.description}` : name));
  }
  select.value = state.variant;
  select.addEventListener("change", () => {
    state.variant = select.value;
    state.overrides = {};
    state.reference = null;
    renderParams();
    void simulate();
  });
  byId("reset").addEventListener("click", () => {
    state.overrides = {};
    state.reference = null;
    renderParams();
    void simulate();
  });
  byId("copy").addEventListener("click", () => {
    const text = variantYaml();
    const out = byId("copy-out");
    const card = el("section", { class: "card" });
    card.append(el("h2", {}, "Variant to paste under variants: in the model"), el("pre", { class: "copy" }, text));
    out.replaceChildren(card);
    void navigator.clipboard?.writeText(text).then(
      () => setStatus("variant copied to the clipboard", false),
      () => undefined,
    );
  });
  byId("download").addEventListener("click", () => {
    if (!state.run) return;
    const data = {
      model: raw.name,
      variant: state.variant,
      overrides: state.overrides,
      checks: state.run.checks,
      metrics: summarize(state.run.result),
    };
    const a = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" })), download: "flowsim-metrics.json" });
    a.click();
  });
  const scrub = byId<HTMLInputElement>("scrub");
  scrub.addEventListener("input", () => setBucket(Number(scrub.value)));
  byId("play").addEventListener("click", () => {
    const button = byId("play");
    if (state.playing) {
      clearInterval(state.playing);
      state.playing = 0;
      button.textContent = "Play";
      return;
    }
    button.textContent = "Pause";
    state.playing = window.setInterval(() => {
      const run = state.run;
      if (!run) return;
      setBucket(state.bucket + 1 >= run.result.buckets ? -1 : state.bucket + 1);
    }, 700);
  });
  renderParams();
  startWorker();
  void simulate();
}

setup();
