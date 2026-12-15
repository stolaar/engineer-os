"""Linux desktop notification abstraction with capability-aware fallback."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class NotificationAction:
    key: str
    label: str


@dataclass(frozen=True)
class NotificationRequest:
    title: str
    body: str
    urgency: str = "normal"
    actions: tuple[NotificationAction, ...] = (
        NotificationAction("start", "Start"),
        NotificationAction("snooze", "Snooze"),
        NotificationAction("skip", "Skip"),
    )
    fallback_command: str | None = None
    timeout_seconds: int = 30


@dataclass(frozen=True)
class NotificationResult:
    delivered: bool
    action_selected: str | None = None
    backend: str = "none"
    supports_actions: bool = False
    error: str | None = None


@dataclass(frozen=True)
class NotifyExecResult:
    returncode: int
    stdout: str
    stderr: str


NotifyRunner = Callable[[Sequence[str], int], NotifyExecResult]


def default_notify_runner(argv: Sequence[str], timeout_seconds: int) -> NotifyExecResult:
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return NotifyExecResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except subprocess.TimeoutExpired:
        return NotifyExecResult(returncode=124, stdout="", stderr="notification action wait timed out")
    except OSError as exc:
        return NotifyExecResult(returncode=1, stdout="", stderr=str(exc))


class Notifier(Protocol):
    """Protocol for desktop or CLI notification delivery."""

    def capabilities(self) -> dict[str, object]: ...

    def send(self, request: NotificationRequest) -> NotificationResult: ...


class LinuxDesktopNotifier:
    """Notifier using `notify-send` with automatic fallback when `--action` is unavailable."""

    def __init__(
        self,
        *,
        notify_send_path: str | None = None,
        runner: NotifyRunner | None = None,
        which_fn: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._explicit_binary = notify_send_path
        self._which = which_fn
        self.runner: NotifyRunner = runner or default_notify_runner

    def _binary(self) -> str | None:
        return self._explicit_binary if self._explicit_binary is not None else self._which("notify-send")

    def supports_actions(self, binary: str) -> bool:
        help_res = self.runner([binary, "--help"], 5)
        combined = f"{help_res.stdout}\n{help_res.stderr}"
        return "--action" in combined and "--wait" in combined

    def capabilities(self) -> dict[str, object]:
        binary = self._binary()
        if not binary:
            return {"available": False, "backend": "notify-send", "supports_actions": False}
        actions_ok = self.supports_actions(binary)
        return {
            "available": True,
            "backend": "notify-send",
            "binary": binary,
            "supports_actions": actions_ok,
        }

    def send(self, request: NotificationRequest) -> NotificationResult:
        binary = self._binary()
        if not binary:
            return NotificationResult(
                delivered=False,
                backend="notify-send",
                supports_actions=False,
                error="notify-send not found; use CLI command directly.",
            )

        actions_ok = self.supports_actions(binary)
        body = request.body
        argv: list[str] = [binary, "-a", "Engineer OS", "-u", request.urgency]

        if actions_ok and request.actions:
            for action in request.actions:
                argv.append(f"--action={action.key}={action.label}")
            argv.append("--wait")
            argv.extend([request.title, body])
            res = self.runner(argv, request.timeout_seconds)
            if res.returncode == 124:
                return NotificationResult(
                    delivered=True,
                    action_selected=None,
                    backend="notify-send",
                    supports_actions=True,
                )
            if res.returncode != 0:
                return NotificationResult(
                    delivered=False,
                    backend="notify-send",
                    supports_actions=True,
                    error=(res.stderr or res.stdout).strip() or f"exit {res.returncode}",
                )
            selected = res.stdout.strip() or None
            valid_keys = {a.key for a in request.actions}
            if selected not in valid_keys:
                selected = None
            return NotificationResult(
                delivered=True,
                action_selected=selected,
                backend="notify-send",
                supports_actions=True,
            )

        # Fallback for older libnotify (e.g. 0.7.9) without --action/--wait support
        if request.fallback_command:
            body = f"{body}\n\nRun: {request.fallback_command}".strip()
        argv.extend([request.title, body])
        res = self.runner(argv, 10)
        if res.returncode != 0:
            return NotificationResult(
                delivered=False,
                backend="notify-send",
                supports_actions=False,
                error=(res.stderr or res.stdout).strip() or f"exit {res.returncode}",
            )
        return NotificationResult(
            delivered=True,
            action_selected=None,
            backend="notify-send",
            supports_actions=False,
        )
