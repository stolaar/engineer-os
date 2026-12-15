"""OpenAI Codex CLI runtime adapter."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from engineer_os.runtime.base import (
    CommandExecutor,
    ExecutionResult,
    InteractiveExecutor,
    RuntimeCapabilities,
    RuntimeInfo,
    default_command_executor,
    default_interactive_executor,
)


CODEX_CAPABILITIES = RuntimeCapabilities(
    supports_interactive=True,
    supports_non_interactive=True,
    supports_structured_output=True,
    experimental=False,
)


class CodexRuntimeAdapter:
    """Adapter for OpenAI `codex` CLI (`codex exec` and interactive `codex`)."""

    name = "codex"

    def __init__(
        self,
        *,
        binary_path: str | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        executor: CommandExecutor | None = None,
        interactive_executor: InteractiveExecutor | None = None,
    ) -> None:
        self._explicit_binary = binary_path
        self._which = which_fn
        self._exec: CommandExecutor = executor or default_command_executor
        self._exec_interactive: InteractiveExecutor = interactive_executor or default_interactive_executor

    def _binary(self) -> str | None:
        return self._explicit_binary if self._explicit_binary is not None else self._which("codex")

    def detect(self) -> RuntimeInfo:
        binary = self._binary()
        if not binary:
            return RuntimeInfo(
                name=self.name,
                available=False,
                version=None,
                binary=None,
                capabilities=CODEX_CAPABILITIES,
                detail="codex binary not found on PATH",
            )
        outcome = self._exec([binary, "--version"], None, 10, None)
        if outcome.returncode != 0:
            detail = (outcome.stderr or outcome.stdout).strip() or f"exit {outcome.returncode}"
            return RuntimeInfo(
                name=self.name,
                available=False,
                version=None,
                binary=binary,
                capabilities=CODEX_CAPABILITIES,
                detail=f"codex --version failed: {detail}",
            )
        lines = [line.strip() for line in outcome.stdout.splitlines() if line.strip() and not line.startswith("WARNING:")]
        version = lines[-1] if lines else "unknown"
        return RuntimeInfo(
            name=self.name,
            available=True,
            version=version,
            binary=binary,
            capabilities=CODEX_CAPABILITIES,
            detail=f"{version} ({binary})",
        )

    def run_non_interactive(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        model: str | None = None,
        timeout_seconds: int = 120,
        cwd: Path | None = None,
    ) -> ExecutionResult:
        binary = self._binary()
        if not binary:
            return ExecutionResult(
                ok=False,
                provider=self.name,
                returncode=127,
                raw_output="",
                error="codex CLI not found on PATH.",
            )

        with tempfile.TemporaryDirectory(prefix="eos-codex-") as tmpdir:
            os.chmod(tmpdir, 0o700)
            tmp_path = Path(tmpdir)
            out_file = tmp_path / "last_message.txt"
            argv: list[str] = [
                binary,
                "exec",
                "--sandbox",
                "read-only",
                "--ephemeral",
                "--skip-git-repo-check",
                "--color",
                "never",
                "-o",
                str(out_file),
            ]
            if model:
                argv.extend(["--model", model])
            if cwd:
                argv.extend(["-C", str(cwd)])
            if json_schema is not None:
                schema_file = tmp_path / "schema.json"
                schema_file.write_text(json.dumps(json_schema), encoding="utf-8")
                schema_file.chmod(0o600)
                argv.extend(["--output-schema", str(schema_file)])
            argv.append("-")

            outcome = self._exec(argv, prompt, timeout_seconds, cwd)
            raw_text = (
                out_file.read_text(encoding="utf-8").strip()
                if out_file.is_file()
                else ""
            ) or outcome.stdout.strip()

            if outcome.timed_out:
                return ExecutionResult(
                    ok=False,
                    provider=self.name,
                    returncode=outcome.returncode,
                    raw_output=raw_text,
                    error=outcome.stderr or "Codex execution timed out.",
                    timed_out=True,
                )
            if outcome.returncode != 0:
                return ExecutionResult(
                    ok=False,
                    provider=self.name,
                    returncode=outcome.returncode,
                    raw_output=raw_text,
                    error=(outcome.stderr or raw_text or f"codex exited with code {outcome.returncode}").strip(),
                )

            parsed: dict[str, Any] | None = None
            if json_schema is not None:
                try:
                    loaded = json.loads(raw_text)
                    if not isinstance(loaded, dict):
                        raise ValueError("Expected JSON object output.")
                    parsed = loaded
                except (json.JSONDecodeError, ValueError) as exc:
                    return ExecutionResult(
                        ok=False,
                        provider=self.name,
                        returncode=outcome.returncode,
                        raw_output=raw_text,
                        error=f"Codex returned invalid structured JSON: {exc}",
                    )
            return ExecutionResult(
                ok=True,
                provider=self.name,
                returncode=0,
                raw_output=raw_text,
                parsed_json=parsed,
            )

    def run_interactive(
        self,
        prompt: str,
        *,
        model: str | None = None,
        cwd: Path | None = None,
    ) -> int:
        binary = self._binary()
        if not binary:
            return 127
        argv: list[str] = [binary, "--sandbox", "read-only"]
        if model:
            argv.extend(["--model", model])
        if cwd:
            argv.extend(["-C", str(cwd)])
        if prompt:
            argv.append(prompt)
        return self._exec_interactive(argv, cwd)
