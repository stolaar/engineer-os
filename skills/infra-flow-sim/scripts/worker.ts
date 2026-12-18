import { evaluateChecks, runVariant, type CheckOutcome } from "./metrics.ts";
import type { SimResult } from "./engine.ts";
import { ModelError, type Issue, type RawModel, type Scalar } from "./model.ts";

export interface RunRequest {
  id: number;
  raw: RawModel;
  variant: string;
  overrides: Record<string, Scalar>;
}

export type RunResponse =
  | {
      id: number;
      ok: true;
      result: SimResult;
      checks: CheckOutcome[];
      warnings: Issue[];
      errors: Issue[];
    }
  | { id: number; ok: false; error: string };

export function execute(request: RunRequest): RunResponse {
  try {
    const run = runVariant(request.raw, request.variant, request.overrides);
    return {
      id: request.id,
      ok: true,
      result: run.result,
      checks: evaluateChecks(request.raw, run),
      warnings: run.warnings,
      errors: run.errors,
    };
  } catch (error) {
    const message =
      error instanceof ModelError
        ? error.issues.map((issue) => `${issue.path}: ${issue.message}`).join("\n")
        : error instanceof Error
          ? error.message
          : String(error);
    return { id: request.id, ok: false, error: message };
  }
}

interface WorkerScope {
  onmessage: ((event: MessageEvent<RunRequest>) => void) | null;
  postMessage: (message: RunResponse) => void;
}

const scope = globalThis as unknown as Partial<WorkerScope> & { document?: unknown };
if (scope.document === undefined && typeof scope.postMessage === "function") {
  scope.onmessage = (event: MessageEvent<RunRequest>) => {
    scope.postMessage?.(execute(event.data));
  };
}
