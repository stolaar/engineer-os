"""Experimental Antigravity (`agy`) CLI runtime adapter."""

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


ANTIGRAVITY_CAPABILITIES = RuntimeCapabilities(
    supports_interactive=True,
    supports_non_interactive=True,
    supports_structured_output=True,
    experimental=True,
)


class AntigravityRuntimeAdapter:
    """Experimental adapter for Antigravity `agy` CLI."""

    name = "antigravity"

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
        return self._explicit_binary if self._explicit_binary is not None else self._which("agy")

    def detect(self) -> RuntimeInfo:
        binary = self._binary()
        if not binary:
            return RuntimeInfo(
                name=self.name,
                available=False,
                version=None,
                binary=None,
                capabilities=ANTIGRAVITY_CAPABILITIES,
                detail="agy binary not found on PATH (experimental)",
            )
        outcome = self._exec([binary, "--version"], None, 10, None)
        if outcome.returncode != 0:
            detail = (outcome.stderr or outcome.stdout).strip() or f"exit {outcome.returncode}"
            return RuntimeInfo(
                name=self.name,
                available=False,
                version=None,
                binary=binary,
                capabilities=ANTIGRAVITY_CAPABILITIES,
                detail=f"agy --version failed: {detail} (experimental)",
            )
        version = outcome.stdout.strip().splitlines()[0] if outcome.stdout.strip() else "unknown"
        return RuntimeInfo(
            name=self.name,
            available=True,
            version=version,
            binary=binary,
            capabilities=ANTIGRAVITY_CAPABILITIES,
            detail=f"{version} ({binary}, experimental)",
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
                error="agy CLI not found on PATH.",
            )

        with tempfile.TemporaryDirectory(prefix="eos-agy-") as tmpdir:
            os.chmod(tmpdir, 0o700)
            tmp_path = Path(tmpdir)
            argv: list[str] = [
                binary,
                f"--print={prompt}",
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--sandbox",
                "--print-timeout",
                f"{timeout_seconds}s",
            ]
            if model:
                argv.extend(["--model", model])
            if json_schema is not None:
                schema_file = tmp_path / "schema.json"
                schema_file.write_text(json.dumps(json_schema), encoding="utf-8")
                schema_file.chmod(0o600)
                argv.extend(["--json-schema", str(schema_file)])

            outcome = self._exec(argv, None, timeout_seconds, cwd)
            raw_text = outcome.stdout.strip()

            if outcome.timed_out:
                return ExecutionResult(
                    ok=False,
                    provider=self.name,
                    returncode=outcome.returncode,
                    raw_output=raw_text,
                    error=outcome.stderr or "Antigravity execution timed out.",
                    timed_out=True,
                )
            if outcome.returncode != 0:
                return ExecutionResult(
                    ok=False,
                    provider=self.name,
                    returncode=outcome.returncode,
                    raw_output=raw_text,
                    error=(outcome.stderr or raw_text or f"agy exited with code {outcome.returncode}").strip(),
                )

            parsed: dict[str, Any] | None = None
            if json_schema is not None:
                try:
                    loaded = json.loads(raw_text)
                    if not isinstance(loaded, dict):
                        raise ValueError("Expected JSON object output.")
                    if loaded.get("status") == "ERROR":
                        return ExecutionResult(
                            ok=False,
                            provider=self.name,
                            returncode=outcome.returncode,
                            raw_output=raw_text,
                            error=str(loaded.get("error") or "Antigravity returned status ERROR."),
                        )
                    if isinstance(loaded.get("structured_output"), dict):
                        parsed = loaded["structured_output"]
                    elif isinstance(loaded.get("response"), str) and loaded["response"].strip():
                        candidate = json.loads(loaded["response"])
                        if not isinstance(candidate, dict):
                            raise ValueError("Expected JSON object in response.")
                        parsed = candidate
                    elif isinstance(loaded.get("result"), str) and loaded["result"].strip():
                        candidate = json.loads(loaded["result"])
                        if not isinstance(candidate, dict):
                            raise ValueError("Expected JSON object in result.")
                        parsed = candidate
                    elif "conversation_id" not in loaded and "status" not in loaded:
                        parsed = loaded
                    else:
                        raise ValueError("Missing structured_output or response JSON object in Antigravity output.")
                except (json.JSONDecodeError, ValueError) as exc:
                    return ExecutionResult(
                        ok=False,
                        provider=self.name,
                        returncode=outcome.returncode,
                        raw_output=raw_text,
                        error=f"Antigravity returned invalid structured JSON: {exc}",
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
        argv: list[str] = [binary, "--sandbox"]
        if model:
            argv.extend(["--model", model])
        if prompt:
            argv.extend(["--prompt-interactive", prompt])
        return self._exec_interactive(argv, cwd)
