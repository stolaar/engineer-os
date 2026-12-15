"""Scheduler abstraction and Linux systemd user timer implementation."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from engineer_os.config import CheckpointConfig, WorkspaceConfig
from engineer_os.paths import write_private_file


DAY_TO_SYSTEMD = {
    "mon": "Mon",
    "tue": "Tue",
    "wed": "Wed",
    "thu": "Thu",
    "fri": "Fri",
    "sat": "Sat",
    "sun": "Sun",
}


class SchedulerError(RuntimeError):
    """Raised when scheduler unit generation or systemd invocation fails."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


CommandRunner = Callable[[Sequence[str]], CommandResult]


def default_command_runner(argv: Sequence[str]) -> CommandResult:
    proc = subprocess.run(list(argv), capture_output=True, text=True, check=False)
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


@dataclass(frozen=True)
class SystemdUnit:
    filename: str
    content: str


class Scheduler(Protocol):
    """Abstraction over OS-level workflow checkpoint scheduling."""

    def preview(self, config: WorkspaceConfig) -> list[SystemdUnit]: ...

    def install(self, config: WorkspaceConfig) -> list[Path]: ...

    def remove(self, workspace_name: str) -> list[Path]: ...

    def status(self, workspace_name: str) -> dict[str, object]: ...


def _on_calendar_expression(config: WorkspaceConfig, checkpoint_name: str, cp: CheckpointConfig) -> str:
    if cp.day:
        days = DAY_TO_SYSTEMD[cp.day]
    else:
        days = ",".join(DAY_TO_SYSTEMD[d] for d in config.schedule.working_days)
    return f"{days} *-*-* {cp.time}:00 {config.schedule.timezone}"


def _unit_prefix(workspace_name: str, checkpoint_name: str) -> str:
    return f"engineer-os-{workspace_name}-{checkpoint_name}"


class SystemdUserScheduler:
    """Manages `~/.config/systemd/user/` services and timers for Engineer OS checkpoints."""

    def __init__(
        self,
        *,
        unit_dir: Path | None = None,
        python_executable: str | None = None,
        src_root: Path | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self.unit_dir = unit_dir or (Path.home() / ".config" / "systemd" / "user")
        self.python_executable = python_executable or sys.executable
        self.src_root = src_root or (Path(__file__).resolve().parent.parent.parent)
        self.runner: CommandRunner = runner or default_command_runner

    def is_available(self) -> tuple[bool, str]:
        systemctl = shutil.which("systemctl")
        if not systemctl:
            return False, "systemctl binary not found"
        res = self.runner([systemctl, "--user", "show-environment"])
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip() or f"exit {res.returncode}"
            return False, f"systemd user session unavailable ({detail})"
        return True, systemctl

    def preview(self, config: WorkspaceConfig) -> list[SystemdUnit]:
        units: list[SystemdUnit] = []
        for cp_name in sorted(config.checkpoints):
            cp = config.checkpoints[cp_name]
            if not cp.enabled:
                continue
            prefix = _unit_prefix(config.name, cp_name)
            service_content = "\n".join(
                [
                    "[Unit]",
                    f"Description=Engineer OS {config.name} {cp_name} checkpoint trigger",
                    "",
                    "[Service]",
                    "Type=oneshot",
                    f"Environment=PYTHONPATH={self.src_root}",
                    f"ExecStart={self.python_executable} -m engineer_os --workspace {config.name} trigger {cp_name}",
                    "",
                ]
            )
            timer_content = "\n".join(
                [
                    "[Unit]",
                    f"Description=Engineer OS {config.name} {cp_name} checkpoint timer",
                    "",
                    "[Timer]",
                    f"OnCalendar={_on_calendar_expression(config, cp_name, cp)}",
                    "Persistent=false",
                    "AccuracySec=1min",
                    "",
                    "[Install]",
                    "WantedBy=timers.target",
                    "",
                ]
            )
            units.append(SystemdUnit(f"{prefix}.service", service_content))
            units.append(SystemdUnit(f"{prefix}.timer", timer_content))
        return units

    def install(self, config: WorkspaceConfig) -> list[Path]:
        units = self.preview(config)
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        timer_names: list[str] = []
        for unit in units:
            target = self.unit_dir / unit.filename
            write_private_file(target, unit.content)
            written.append(target)
            if unit.filename.endswith(".timer"):
                timer_names.append(unit.filename)

        systemctl = shutil.which("systemctl") or "systemctl"
        reload_res = self.runner([systemctl, "--user", "daemon-reload"])
        if reload_res.returncode != 0:
            raise SchedulerError(f"systemctl --user daemon-reload failed: {reload_res.stderr.strip()}")
        for timer in timer_names:
            enable_res = self.runner([systemctl, "--user", "enable", "--now", timer])
            if enable_res.returncode != 0:
                raise SchedulerError(f"Failed to enable {timer}: {enable_res.stderr.strip()}")
        return written

    def remove(self, workspace_name: str) -> list[Path]:
        if not self.unit_dir.is_dir():
            return []
        pattern = f"engineer-os-{workspace_name}-*"
        matches = sorted(self.unit_dir.glob(pattern))
        systemctl = shutil.which("systemctl") or "systemctl"
        for path in matches:
            if path.name.endswith(".timer"):
                self.runner([systemctl, "--user", "disable", "--now", path.name])
            path.unlink(missing_ok=True)
        if matches:
            self.runner([systemctl, "--user", "daemon-reload"])
        return matches

    def status(self, workspace_name: str) -> dict[str, object]:
        installed = (
            sorted(p.name for p in self.unit_dir.glob(f"engineer-os-{workspace_name}-*.timer"))
            if self.unit_dir.is_dir()
            else []
        )
        available, detail = self.is_available()
        return {
            "backend": "systemd-user",
            "available": available,
            "detail": detail,
            "unit_dir": str(self.unit_dir),
            "installed_timers": installed,
        }
