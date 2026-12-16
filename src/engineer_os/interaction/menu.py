"""Desktop launcher menu (`rofi` / `zenity`) for zero-terminal Engineer OS actions."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol


CAPTURE_KINDS = (
    "activity",
    "commitment",
    "waiting",
    "blocker",
    "risk",
    "objective",
    "responsibility",
)


@dataclass(frozen=True)
class MenuExecResult:
    returncode: int
    stdout: str
    stderr: str


MenuRunnerFn = Callable[[Sequence[str], str | None], MenuExecResult]


def default_menu_runner(argv: Sequence[str], stdin_text: str | None) -> MenuExecResult:
    try:
        proc = subprocess.run(
            list(argv),
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
        return MenuExecResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except OSError as exc:
        return MenuExecResult(returncode=1, stdout="", stderr=str(exc))


class DesktopMenuError(RuntimeError):
    """Raised when no supported desktop menu backend is available."""


class DesktopMenuProtocol(Protocol):
    """Protocol for interactive desktop selection and single-line text prompts."""

    def detect_backend(self, preference: str = "auto") -> str | None: ...

    def pick(self, prompt: str, options: Sequence[str]) -> str | None: ...

    def prompt_text(self, prompt: str) -> str | None: ...


class DesktopMenu:
    """`rofi` (primary) and `zenity` (fallback) prompt helper using argv-only subprocesses."""

    def __init__(
        self,
        *,
        preference: str = "auto",
        runner: MenuRunnerFn | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self.preference = preference
        self.runner: MenuRunnerFn = runner or default_menu_runner
        self._which = which_fn

    def detect_backend(self, preference: str | None = None) -> str | None:
        pref = preference if preference is not None else self.preference
        if pref in ("rofi", "zenity"):
            return pref if self._which(pref) else None
        for candidate in ("rofi", "zenity"):
            if self._which(candidate):
                return candidate
        return None

    def _resolve_backend(self) -> tuple[str, str]:
        backend = self.detect_backend()
        if not backend:
            raise DesktopMenuError(
                "No desktop menu backend found (install `rofi` or `zenity`, or pass `--backend`)."
            )
        binary = self._which(backend) or backend
        return backend, binary

    def pick(self, prompt: str, options: Sequence[str]) -> str | None:
        if not options:
            return None
        backend, binary = self._resolve_backend()
        if backend == "rofi":
            argv = [binary, "-dmenu", "-i", "-p", prompt]
            res = self.runner(argv, "\n".join(options) + "\n")
        else:
            argv = [
                binary,
                "--list",
                "--title",
                prompt,
                "--column",
                "Action",
                *options,
            ]
            res = self.runner(argv, None)
        if res.returncode != 0:
            return None
        selected = res.stdout.strip()
        return selected if selected in options else None

    def prompt_text(self, prompt: str) -> str | None:
        backend, binary = self._resolve_backend()
        if backend == "rofi":
            argv = [binary, "-dmenu", "-p", prompt, "-lines", "0"]
            res = self.runner(argv, "")
        else:
            argv = [binary, "--entry", "--title", prompt, "--text", prompt]
            res = self.runner(argv, None)
        if res.returncode != 0:
            return None
        text = res.stdout.strip()
        return text or None
