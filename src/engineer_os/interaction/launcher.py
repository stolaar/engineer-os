"""Safe terminal emulator and tmux launcher for interactive check-in sessions."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


SUPPORTED_TERMINALS = ("tmux", "alacritty", "gnome-terminal", "kitty", "konsole", "x-terminal-emulator")


@dataclass(frozen=True)
class LaunchResult:
    launched: bool
    backend: str
    argv: tuple[str, ...]
    error: str | None = None


ProcessSpawner = Callable[[Sequence[str]], None]


def default_spawner(argv: Sequence[str]) -> None:
    subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


class TerminalLauncher:
    """Builds and spawns safe argv-only commands to open an interactive `eos` check-in."""

    def __init__(
        self,
        *,
        python_executable: str | None = None,
        src_root: Path | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
        spawner: ProcessSpawner | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.python_executable = python_executable or shutil.which("python3") or "python3"
        self.src_root = src_root or Path(__file__).resolve().parent.parent.parent
        self._which = which_fn
        self._spawn = spawner or default_spawner
        self._env = os.environ if env is None else env

    def detect_backend(self, preference: str = "auto") -> str | None:
        if preference == "none":
            return None
        if preference == "tmux":
            return "tmux" if self._which("tmux") else None
        if preference != "auto":
            return preference if self._which(preference) else None
        if self._env.get("TMUX") and self._which("tmux"):
            return "tmux"
        for candidate in ("alacritty", "gnome-terminal", "kitty", "konsole", "x-terminal-emulator", "tmux"):
            if self._which(candidate):
                return candidate
        return None

    def build_command(
        self,
        checkpoint: str,
        workspace_name: str,
        *,
        preference: str = "auto",
        tmux_session: str | None = None,
    ) -> tuple[str, list[str]]:
        backend = self.detect_backend(preference)
        if backend is None:
            raise RuntimeError(f"No terminal backend available for preference={preference!r}.")

        eos_cmd = [
            "env",
            f"PYTHONPATH={self.src_root}",
            self.python_executable,
            "-m",
            "engineer_os",
            "--workspace",
            workspace_name,
            "checkin",
            checkpoint,
        ]
        if backend == "tmux":
            tmux_bin = self._which("tmux") or "tmux"
            if tmux_session:
                return "tmux", [tmux_bin, "new-window", "-t", tmux_session, "-n", f"eos-{checkpoint}", *eos_cmd]
            if self._env.get("TMUX"):
                return "tmux", [tmux_bin, "new-window", "-n", f"eos-{checkpoint}", *eos_cmd]
            return "tmux", [tmux_bin, "new-session", "-d", "-s", f"eos-{workspace_name}", *eos_cmd]
        if backend in ("alacritty", "x-terminal-emulator", "konsole"):
            term_bin = self._which(backend) or backend
            return backend, [term_bin, "-e", *eos_cmd]
        if backend == "gnome-terminal":
            term_bin = self._which("gnome-terminal") or "gnome-terminal"
            return backend, [term_bin, "--", *eos_cmd]
        if backend == "kitty":
            term_bin = self._which("kitty") or "kitty"
            return backend, [term_bin, *eos_cmd]
        raise RuntimeError(f"Unsupported terminal backend: {backend}")

    def launch_checkin(
        self,
        checkpoint: str,
        workspace_name: str,
        *,
        preference: str = "auto",
        tmux_session: str | None = None,
    ) -> LaunchResult:
        try:
            backend, argv = self.build_command(
                checkpoint,
                workspace_name,
                preference=preference,
                tmux_session=tmux_session,
            )
            self._spawn(argv)
            return LaunchResult(launched=True, backend=backend, argv=tuple(argv))
        except (OSError, RuntimeError) as exc:
            return LaunchResult(launched=False, backend=preference, argv=(), error=str(exc))
