"""Anthropic Claude Code CLI runtime adapter."""

from __future__ import annotations

import json
import shutil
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


CLAUDE_CAPABILITIES = RuntimeCapabilities(
    supports_interactive=True,
    supports_non_interactive=True,
    supports_structured_output=True,
    experimental=False,
)


class ClaudeRuntimeAdapter:
    """Adapter for Anthropic `claude` CLI (`claude -p` and interactive `claude`)."""

    name = "claude"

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
        return self._explicit_binary if self._explicit_binary is not None else self._which("claude")

    def detect(self) -> RuntimeInfo:
        binary = self._binary()
        if not binary:
            return RuntimeInfo(
                name=self.name,
                available=False,
                version=None,
                binary=None,
                capabilities=CLAUDE_CAPABILITIES,
                detail="claude binary not found on PATH",
            )
        outcome = self._exec([binary, "--version"], None, 10, None)
        if outcome.returncode != 0:
            detail = (outcome.stderr or outcome.stdout).strip() or f"exit {outcome.returncode}"
            return RuntimeInfo(
                name=self.name,
                available=False,
                version=None,
                binary=binary,
                capabilities=CLAUDE_CAPABILITIES,
                detail=f"claude --version failed: {detail}",
            )
        version = outcome.stdout.strip().splitlines()[0] if outcome.stdout.strip() else "unknown"
        return RuntimeInfo(
            name=self.name,
            available=True,
            version=version,
            binary=binary,
            capabilities=CLAUDE_CAPABILITIES,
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
                error="claude CLI not found on PATH.",
            )

        argv: list[str] = [
            binary,
            "-p",
            "--output-format",
            "json",
            "--permission-mode",
            "plan",
            "--tools",
            "",
            "--no-session-persistence",
        ]
        if model:
            argv.extend(["--model", model])
        if json_schema is not None:
            argv.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"))])

        outcome = self._exec(argv, prompt, timeout_seconds, cwd)
        raw_text = outcome.stdout.strip()

        if outcome.timed_out:
            return ExecutionResult(
                ok=False,
                provider=self.name,
                returncode=outcome.returncode,
                raw_output=raw_text,
                error=outcome.stderr or "Claude execution timed out.",
                timed_out=True,
            )
        if outcome.returncode != 0:
            return ExecutionResult(
                ok=False,
                provider=self.name,
                returncode=outcome.returncode,
                raw_output=raw_text,
                error=(outcome.stderr or raw_text or f"claude exited with code {outcome.returncode}").strip(),
            )

        parsed: dict[str, Any] | None = None
        if json_schema is not None:
            try:
                envelope = json.loads(raw_text)
                if isinstance(envelope, dict) and isinstance(envelope.get("structured_output"), dict):
                    parsed = envelope["structured_output"]
                elif isinstance(envelope, dict) and isinstance(envelope.get("result"), str):
                    candidate = json.loads(envelope["result"])
                    if not isinstance(candidate, dict):
                        raise ValueError("Expected JSON object in result.")
                    parsed = candidate
                elif isinstance(envelope, dict) and "proposed_operations" in envelope:
                    parsed = envelope
                else:
                    raise ValueError("Missing structured_output JSON object in Claude response.")
            except (json.JSONDecodeError, ValueError) as exc:
                return ExecutionResult(
                    ok=False,
                    provider=self.name,
                    returncode=outcome.returncode,
                    raw_output=raw_text,
                    error=f"Claude returned invalid structured JSON: {exc}",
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
        argv: list[str] = [binary, "--permission-mode", "plan"]
        if model:
            argv.extend(["--model", model])
        if prompt:
            argv.append(prompt)
        return self._exec_interactive(argv, cwd)
