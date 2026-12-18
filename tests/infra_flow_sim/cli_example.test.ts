import { describe, expect, test } from "bun:test";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { evaluateChecks, runVariant } from "../../skills/infra-flow-sim/scripts/metrics.ts";
import { buildModel, lint, paramValues } from "../../skills/infra-flow-sim/scripts/model.ts";
import { loadRaw } from "../../skills/infra-flow-sim/scripts/flowsim.ts";

const ROOT = resolve(import.meta.dir, "../..");
const CLI = join(ROOT, "skills/infra-flow-sim/scripts/flowsim.ts");
const EXAMPLE = join(ROOT, "skills/infra-flow-sim/references/example-storefront.yaml");

function runCli(args: string[]) {
  const proc = Bun.spawnSync(["bun", CLI, ...args], { cwd: ROOT });
  return {
    exitCode: proc.exitCode,
    stdout: proc.stdout.toString(),
    stderr: proc.stderr.toString(),
  };
}

describe("example model and CLI", () => {
  test("example validates with zero errors across all variants", () => {
    const res = runCli(["validate", EXAMPLE]);
    expect(res.exitCode).toBe(0);
    const report = JSON.parse(res.stdout);
    expect(report.ok).toBe(true);
    for (const variant of ["baseline", ...report.variants]) {
      expect(report.report[variant].errors).toEqual([]);
    }
  });

  const rawExample = loadRaw(EXAMPLE);
  for (const variant of ["baseline", ...Object.keys(rawExample.variants)]) {
    test(`example variant "${variant}" simulates within budget`, () => {
      const run = runVariant(rawExample, variant);
      expect(run.result.truncated).toBe(false);
      expect(run.result.wall_ms).toBeLessThan(5_000);
      expect(run.errors).toEqual([]);
      if (variant === "backfill_incident") {
        const checks = evaluateChecks(rawExample, run);
        const lostCheck = checks.find((c) => c.metric === "loader.lost");
        expect(lostCheck?.pass).toBe(false);
        expect(lostCheck?.value ?? 0).toBeGreaterThan(10_000);
      }
      if (variant === "backfill_fixed") {
        const checks = evaluateChecks(rawExample, run);
        const lostCheck = checks.find((c) => c.metric === "loader.lost");
        expect(lostCheck?.pass).toBe(true);
        expect(lostCheck?.value).toBe(0);
      }
    });
  }

  test("render embeds model data and neutralizes </script> and <!-- via scriptSafe", () => {
    const dir = mkdtempSync(join(tmpdir(), "flowsim-test-"));
    try {
      const modelPath = join(dir, "inject.json");
      const outPath = join(dir, "page.html");
      writeFileSync(
        modelPath,
        JSON.stringify({
          name: "ScriptSafe </script> <!-- test",
          description: "Contains </script> and <!-- markers",
          window: { hours: 0.1, seed: 1, bucket_minutes: 6 },
          nodes: [
            { id: "src", type: "source", rate: 1 },
            { id: "svc", type: "service", service_time: 0.01 },
          ],
          edges: [{ from: "src", to: "svc" }],
        }),
      );
      const res = runCli(["render", modelPath, "--out", outPath]);
      expect(res.exitCode).toBe(0);
      const html = readFileSync(outPath, "utf8");
      expect(html).toContain("FLOWSIM_DATA");
      expect(html).toContain("ScriptSafe &lt;/script&gt; &lt;!-- test");
      // Inside inline <script>, raw </script> or <!-- from data must be escaped
      const scriptIdx = html.indexOf("const FLOWSIM_DATA =");
      expect(scriptIdx).toBeGreaterThan(0);
      const dataLine = html.slice(scriptIdx, html.indexOf("\n", scriptIdx));
      expect(dataLine).toContain("<\\/script>");
      expect(dataLine).toContain("<\\!--");
      expect(dataLine).not.toContain("</script>");
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
