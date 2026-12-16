"""Safe terminal emulator and tmux launcher for interactive check-in sessions."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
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
        self.python_executable = python_executable or sys.executable or shutil.which("python3") or "python3"
        self.src_root = src_root or Path(__file__).resolve().parent.parent.parent
        self._which = which_fn
        self._use_local_bin_fallback = which_fn is shutil.which
        self._spawn = spawner or default_spawner
        self._env = os.environ if env is None else env

    def _find_binary(self, name: str) -> str | None:
        found = self._which(name)
        if found:
            return found
        if self._use_local_bin_fallback:
            local_candidate = Path.home() / ".local" / "bin" / name
            if local_candidate.is_file() and os.access(local_candidate, os.X_OK):
                return str(local_candidate)
        return None

    def detect_backend(self, preference: str = "auto") -> str | None:
        if preference == "none":
            return None
        if preference == "tmux":
            return "tmux" if self._find_binary("tmux") else None
        if preference != "auto":
            return preference if self._find_binary(preference) else None
        if self._env.get("TMUX") and self._find_binary("tmux"):
            return "tmux"
        for candidate in ("alacritty", "gnome-terminal", "kitty", "konsole", "x-terminal-emulator", "tmux"):
            if self._find_binary(candidate):
                return candidate
        return None

    def build_eos_command(
        self,
        eos_args: Sequence[str],
        workspace_name: str,
        *,
        window_name: str = "eos",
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
            *eos_args,
        ]
        if backend == "tmux":
            tmux_bin = self._find_binary("tmux") or "tmux"
            if tmux_session:
                return "tmux", [tmux_bin, "new-window", "-t", tmux_session, "-n", window_name, *eos_cmd]
            if self._env.get("TMUX"):
                return "tmux", [tmux_bin, "new-window", "-n", window_name, *eos_cmd]
            return "tmux", [tmux_bin, "new-session", "-d", "-s", f"eos-{workspace_name}", *eos_cmd]
        if backend in ("alacritty", "x-terminal-emulator", "konsole"):
            term_bin = self._find_binary(backend) or backend
            return backend, [term_bin, "-e", *eos_cmd]
        if backend == "gnome-terminal":
            term_bin = self._find_binary("gnome-terminal") or "gnome-terminal"
            return backend, [term_bin, "--", *eos_cmd]
        if backend == "kitty":
            term_bin = self._find_binary("kitty") or "kitty"
            return backend, [term_bin, *eos_cmd]
        raise RuntimeError(f"Unsupported terminal backend: {backend}")

    def build_command(
        self,
        checkpoint: str,
        workspace_name: str,
        *,
        preference: str = "auto",
        tmux_session: str | None = None,
    ) -> tuple[str, list[str]]:
        return self.build_eos_command(
            ["checkin", checkpoint],
            workspace_name,
            window_name=f"eos-{checkpoint}",
            preference=preference,
            tmux_session=tmux_session,
        )

    def launch_eos_command(
        self,
        eos_args: Sequence[str],
        workspace_name: str,
        *,
        window_name: str = "eos",
        preference: str = "auto",
        tmux_session: str | None = None,
    ) -> LaunchResult:
        try:
            backend, argv = self.build_eos_command(
                eos_args,
                workspace_name,
                window_name=window_name,
                preference=preference,
                tmux_session=tmux_session,
            )
            self._spawn(argv)
            return LaunchResult(launched=True, backend=backend, argv=tuple(argv))
        except (OSError, RuntimeError) as exc:
            return LaunchResult(launched=False, backend=preference, argv=(), error=str(exc))

    def launch_checkin(
        self,
        checkpoint: str,
        workspace_name: str,
        *,
        preference: str = "auto",
        tmux_session: str | None = None,
    ) -> LaunchResult:
        return self.launch_eos_command(
            ["checkin", checkpoint],
            workspace_name,
            window_name=f"eos-{checkpoint}",
            preference=preference,
            tmux_session=tmux_session,
        )
