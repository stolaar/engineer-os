"""Capability-based AI runtime adapter contract and command execution helpers."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class RuntimeCapabilities:
    """Explicit capabilities supported by a runtime adapter."""

    supports_interactive: bool
    supports_non_interactive: bool
    supports_structured_output: bool
    experimental: bool = False


@dataclass(frozen=True)
class RuntimeInfo:
    """Availability and version status of a configured AI CLI runtime."""

    name: str
    available: bool
    version: str | None
    binary: str | None
    capabilities: RuntimeCapabilities
    detail: str


@dataclass(frozen=True)
class ExecutionResult:
    """Normalized result returned from non-interactive or interactive runtime calls."""

    ok: bool
    provider: str
    returncode: int
    raw_output: str
    parsed_json: dict[str, Any] | None = None
    error: str | None = None
    timed_out: bool = False


@dataclass(frozen=True)
class ProcessOutcome:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


CommandExecutor = Callable[[Sequence[str], str | None, int, Path | None], ProcessOutcome]
InteractiveExecutor = Callable[[Sequence[str], Path | None], int]


def default_command_executor(
    argv: Sequence[str],
    stdin_text: str | None,
    timeout_seconds: int,
    cwd: Path | None,
) -> ProcessOutcome:
    try:
        proc = subprocess.run(
            list(argv),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            cwd=str(cwd) if cwd else None,
            check=False,
        )
        return ProcessOutcome(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except subprocess.TimeoutExpired as exc:
        return ProcessOutcome(
            returncode=124,
            stdout=exc.stdout if isinstance(exc.stdout, str) else "",
            stderr="Runtime execution timed out.",
            timed_out=True,
        )
    except OSError as exc:
        return ProcessOutcome(returncode=1, stdout="", stderr=str(exc))


def default_interactive_executor(argv: Sequence[str], cwd: Path | None) -> int:
    try:
        proc = subprocess.run(list(argv), cwd=str(cwd) if cwd else None, check=False)
        return proc.returncode
    except OSError:
        return 1


class RuntimeAdapter(Protocol):
    """Contract implemented by each AI coding CLI runtime adapter."""

    name: str

    def detect(self) -> RuntimeInfo: ...

    def run_non_interactive(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        model: str | None = None,
        timeout_seconds: int = 120,
        cwd: Path | None = None,
    ) -> ExecutionResult: ...

    def run_interactive(
        self,
        prompt: str,
        *,
        model: str | None = None,
        cwd: Path | None = None,
    ) -> int: ...
