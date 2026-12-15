"""Configuration loading, validation, and serialization for Engineer OS."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from engineer_os.paths import AppPaths, WorkspacePaths, validate_workspace_name, write_private_file


VALID_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_TO_WEEKDAY = {day: idx for idx, day in enumerate(VALID_DAYS)}
VALID_PROVIDERS = ("codex", "claude", "antigravity", "none")
VALID_MISSED_POLICIES = ("skip", "prompt_once")
VALID_TERMINALS = ("auto", "tmux", "alacritty", "gnome-terminal", "kitty", "konsole", "x-terminal-emulator", "none")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_CHECKPOINT_NAMES = ("morning", "midday", "shutdown", "weekly")


class ConfigError(ValueError):
    """Raised when configuration is missing, malformed, or fails validation."""


def parse_hhmm(value: str, field_name: str = "time") -> time:
    """Parse strict `HH:MM` 24-hour time."""
    if not isinstance(value, str) or not TIME_RE.fullmatch(value):
        raise ConfigError(f"{field_name} must be in HH:MM 24-hour format (got {value!r}).")
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour=hour, minute=minute)


def detect_local_timezone() -> str:
    """Detect the host's IANA timezone without hardcoding personal defaults."""
    tz_env = os.environ.get("TZ", "").strip()
    if tz_env and not tz_env.startswith(":"):
        try:
            ZoneInfo(tz_env)
            return tz_env
        except ZoneInfoNotFoundError:
            pass

    etc_timezone = Path("/etc/timezone")
    if etc_timezone.is_file():
        candidate = etc_timezone.read_text(encoding="utf-8").strip()
        if candidate:
            try:
                ZoneInfo(candidate)
                return candidate
            except ZoneInfoNotFoundError:
                pass

    localtime = Path("/etc/localtime")
    if localtime.exists():
        try:
            resolved = str(localtime.resolve())
            marker = "zoneinfo/"
            if marker in resolved:
                candidate = resolved.split(marker, 1)[1]
                ZoneInfo(candidate)
                return candidate
        except (OSError, ZoneInfoNotFoundError):
            pass

    return "UTC"


@dataclass(frozen=True)
class GlobalConfig:
    """Global Engineer OS configuration (`~/.config/engineer-os/config.toml`)."""

    default_workspace: str = "work"


@dataclass(frozen=True)
class AgentConfig:
    """AI runtime configuration for a workspace."""

    provider: str = "antigravity"
    model: str | None = None
    timeout_seconds: int = 120


@dataclass(frozen=True)
class ScheduleConfig:
    """Working schedule and pause configuration."""

    timezone: str = "UTC"
    working_days: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri")
    work_start: str = "09:00"
    work_end: str = "17:00"
    paused_until: str | None = None
    pause_reason: str | None = None


@dataclass(frozen=True)
class CheckpointConfig:
    """Per-checkpoint schedule and missed-run policy."""

    enabled: bool = True
    time: str = "09:00"
    day: str | None = None
    window_minutes: int = 120
    missed_policy: str = "skip"


@dataclass(frozen=True)
class NotificationsConfig:
    """Desktop notification and interactive terminal launcher settings."""

    enabled: bool = True
    snooze_minutes: int = 15
    max_reminders: int = 1
    terminal: str = "auto"
    tmux_session: str | None = None


@dataclass(frozen=True)
class AccountabilityConfig:
    """Behavioral thresholds for deterministic staleness detection."""

    stale_responsibility_days: int = 7
    stale_project_days: int = 14


@dataclass(frozen=True)
class PrivacyConfig:
    """Privacy and external integration opt-in flags."""

    external_integrations: bool = False


def default_checkpoints() -> dict[str, CheckpointConfig]:
    return {
        "morning": CheckpointConfig(enabled=True, time="09:00", window_minutes=180, missed_policy="skip"),
        "midday": CheckpointConfig(enabled=True, time="13:00", window_minutes=120, missed_policy="skip"),
        "shutdown": CheckpointConfig(enabled=True, time="17:00", window_minutes=180, missed_policy="skip"),
        "weekly": CheckpointConfig(enabled=True, time="16:30", day="fri", window_minutes=180, missed_policy="skip"),
    }


@dataclass(frozen=True)
class WorkspaceConfig:
    """Full validated configuration for one isolated Engineer OS workspace."""

    name: str
    agent: AgentConfig = field(default_factory=AgentConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    checkpoints: dict[str, CheckpointConfig] = field(default_factory=default_checkpoints)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)
    accountability: AccountabilityConfig = field(default_factory=AccountabilityConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    enabled_workflows: tuple[str, ...] = ("professional-accountability",)

    @classmethod
    def create_default(
        cls,
        name: str,
        *,
        provider: str = "antigravity",
        timezone_name: str | None = None,
    ) -> WorkspaceConfig:
        tz = timezone_name or detect_local_timezone()
        cfg = cls(
            name=name,
            agent=AgentConfig(provider=provider),
            schedule=ScheduleConfig(timezone=tz),
        )
        validate_workspace_config(cfg)
        return cfg


def validate_workspace_config(config: WorkspaceConfig) -> None:
    """Validate all invariants of a WorkspaceConfig, raising ConfigError on any violation."""
    validate_workspace_name(config.name)

    if config.agent.provider not in VALID_PROVIDERS:
        raise ConfigError(f"agent.provider must be one of {VALID_PROVIDERS} (got {config.agent.provider!r}).")
    if config.agent.timeout_seconds < 5 or config.agent.timeout_seconds > 1800:
        raise ConfigError("agent.timeout_seconds must be between 5 and 1800.")

    try:
        ZoneInfo(config.schedule.timezone)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Unknown IANA timezone: {config.schedule.timezone!r}.") from exc

    if not config.schedule.working_days:
        raise ConfigError("schedule.working_days cannot be empty.")
    for day in config.schedule.working_days:
        if day not in VALID_DAYS:
            raise ConfigError(f"Invalid working day {day!r}; expected one of {VALID_DAYS}.")

    start = parse_hhmm(config.schedule.work_start, "schedule.work_start")
    end = parse_hhmm(config.schedule.work_end, "schedule.work_end")
    if start >= end:
        raise ConfigError("schedule.work_start must be earlier than schedule.work_end.")

    if config.schedule.paused_until not in (None, "", "indefinite"):
        raw = config.schedule.paused_until
        try:
            if len(raw) == 10:
                date.fromisoformat(raw)
            else:
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    raise ConfigError("schedule.paused_until datetime must include a timezone offset.")
        except ValueError as exc:
            raise ConfigError(
                "schedule.paused_until must be 'indefinite', YYYY-MM-DD, or ISO-8601 datetime with timezone."
            ) from exc

    for cp_name, cp in config.checkpoints.items():
        parse_hhmm(cp.time, f"checkpoints.{cp_name}.time")
        if cp.day is not None and cp.day not in VALID_DAYS:
            raise ConfigError(f"checkpoints.{cp_name}.day must be one of {VALID_DAYS}.")
        if cp.window_minutes < 5 or cp.window_minutes > 720:
            raise ConfigError(f"checkpoints.{cp_name}.window_minutes must be between 5 and 720.")
        if cp.missed_policy not in VALID_MISSED_POLICIES:
            raise ConfigError(
                f"checkpoints.{cp_name}.missed_policy must be one of {VALID_MISSED_POLICIES}."
            )

    if config.notifications.snooze_minutes < 1 or config.notifications.snooze_minutes > 240:
        raise ConfigError("notifications.snooze_minutes must be between 1 and 240.")
    if config.notifications.max_reminders < 0 or config.notifications.max_reminders > 3:
        raise ConfigError("notifications.max_reminders must be between 0 and 3.")
    if config.notifications.terminal not in VALID_TERMINALS:
        raise ConfigError(f"notifications.terminal must be one of {VALID_TERMINALS}.")

    if config.accountability.stale_responsibility_days < 1:
        raise ConfigError("accountability.stale_responsibility_days must be >= 1.")
    if config.accountability.stale_project_days < 1:
        raise ConfigError("accountability.stale_project_days must be >= 1.")

    if not isinstance(config.privacy.external_integrations, bool):
        raise ConfigError("privacy.external_integrations must be a boolean.")


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(value)!r}")


def dump_global_config(config: GlobalConfig) -> str:
    return f"default_workspace = {_toml_value(config.default_workspace)}\n"


def dump_workspace_config(config: WorkspaceConfig) -> str:
    validate_workspace_config(config)
    lines: list[str] = [
        "[workspace]",
        f"name = {_toml_value(config.name)}",
        f"enabled_workflows = {_toml_value(config.enabled_workflows)}",
        "",
        "[agent]",
        f"provider = {_toml_value(config.agent.provider)}",
    ]
    if config.agent.model:
        lines.append(f"model = {_toml_value(config.agent.model)}")
    lines.append(f"timeout_seconds = {_toml_value(config.agent.timeout_seconds)}")

    lines.extend(
        [
            "",
            "[schedule]",
            f"timezone = {_toml_value(config.schedule.timezone)}",
            f"working_days = {_toml_value(config.schedule.working_days)}",
            f"work_start = {_toml_value(config.schedule.work_start)}",
            f"work_end = {_toml_value(config.schedule.work_end)}",
        ]
    )
    if config.schedule.paused_until:
        lines.append(f"paused_until = {_toml_value(config.schedule.paused_until)}")
    if config.schedule.pause_reason:
        lines.append(f"pause_reason = {_toml_value(config.schedule.pause_reason)}")

    for cp_name in sorted(config.checkpoints):
        cp = config.checkpoints[cp_name]
        lines.extend(
            [
                "",
                f"[checkpoints.{cp_name}]",
                f"enabled = {_toml_value(cp.enabled)}",
                f"time = {_toml_value(cp.time)}",
            ]
        )
        if cp.day:
            lines.append(f"day = {_toml_value(cp.day)}")
        lines.append(f"window_minutes = {_toml_value(cp.window_minutes)}")
        lines.append(f"missed_policy = {_toml_value(cp.missed_policy)}")

    lines.extend(
        [
            "",
            "[notifications]",
            f"enabled = {_toml_value(config.notifications.enabled)}",
            f"snooze_minutes = {_toml_value(config.notifications.snooze_minutes)}",
            f"max_reminders = {_toml_value(config.notifications.max_reminders)}",
            f"terminal = {_toml_value(config.notifications.terminal)}",
        ]
    )
    if config.notifications.tmux_session:
        lines.append(f"tmux_session = {_toml_value(config.notifications.tmux_session)}")

    lines.extend(
        [
            "",
            "[accountability]",
            f"stale_responsibility_days = {_toml_value(config.accountability.stale_responsibility_days)}",
            f"stale_project_days = {_toml_value(config.accountability.stale_project_days)}",
            "",
            "[privacy]",
            f"external_integrations = {_toml_value(config.privacy.external_integrations)}",
            "",
        ]
    )
    return "\n".join(lines)


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Unexpected root TOML structure in {path}.")
    return data


def load_global_config(paths: AppPaths) -> GlobalConfig:
    if not paths.global_config_file.exists():
        raise ConfigError("Engineer OS is not initialized yet. Run `eos init` first.")
    data = _read_toml(paths.global_config_file)
    default_ws = data.get("default_workspace")
    if not isinstance(default_ws, str):
        raise ConfigError(f"Missing string 'default_workspace' in {paths.global_config_file}.")
    validate_workspace_name(default_ws)
    return GlobalConfig(default_workspace=default_ws)


def save_global_config(paths: AppPaths, config: GlobalConfig) -> Path:
    validate_workspace_name(config.default_workspace)
    return write_private_file(paths.global_config_file, dump_global_config(config))


def load_workspace_config(ws_paths: WorkspacePaths) -> WorkspaceConfig:
    data = _read_toml(ws_paths.config_file)
    ws_sec = data.get("workspace", {})
    if not isinstance(ws_sec, dict):
        raise ConfigError(f"[workspace] must be a table in {ws_paths.config_file}.")
    name = ws_sec.get("name", ws_paths.name)
    if name != ws_paths.name:
        raise ConfigError(f"Workspace name mismatch in {ws_paths.config_file}: {name!r} != {ws_paths.name!r}.")

    raw_workflows = ws_sec.get("enabled_workflows", ["professional-accountability"])
    if not isinstance(raw_workflows, list) or not all(isinstance(w, str) for w in raw_workflows):
        raise ConfigError("workspace.enabled_workflows must be a list of strings.")

    agent_sec = data.get("agent", {})
    sched_sec = data.get("schedule", {})
    notif_sec = data.get("notifications", {})
    acc_sec = data.get("accountability", {})
    priv_sec = data.get("privacy", {})
    raw_checkpoints = data.get("checkpoints", {})

    if not all(
        isinstance(sec, dict) for sec in (agent_sec, sched_sec, notif_sec, acc_sec, priv_sec, raw_checkpoints)
    ):
        raise ConfigError(f"Configuration sections in {ws_paths.config_file} must be tables.")

    defaults = default_checkpoints()
    checkpoints: dict[str, CheckpointConfig] = dict(defaults)
    for cp_name, cp_raw in raw_checkpoints.items():
        if not isinstance(cp_raw, dict):
            raise ConfigError(f"[checkpoints.{cp_name}] must be a table.")
        base = defaults.get(cp_name, CheckpointConfig())
        checkpoints[cp_name] = CheckpointConfig(
            enabled=bool(cp_raw.get("enabled", base.enabled)),
            time=str(cp_raw.get("time", base.time)),
            day=cp_raw.get("day", base.day),
            window_minutes=int(cp_raw.get("window_minutes", base.window_minutes)),
            missed_policy=str(cp_raw.get("missed_policy", base.missed_policy)),
        )

    raw_days = sched_sec.get("working_days", ["mon", "tue", "wed", "thu", "fri"])
    if not isinstance(raw_days, list) or not all(isinstance(d, str) for d in raw_days):
        raise ConfigError("schedule.working_days must be a list of weekday abbreviations.")

    cfg = WorkspaceConfig(
        name=name,
        enabled_workflows=tuple(raw_workflows),
        agent=AgentConfig(
            provider=str(agent_sec.get("provider", "antigravity")),
            model=agent_sec.get("model"),
            timeout_seconds=int(agent_sec.get("timeout_seconds", 120)),
        ),
        schedule=ScheduleConfig(
            timezone=str(sched_sec.get("timezone", "UTC")),
            working_days=tuple(raw_days),
            work_start=str(sched_sec.get("work_start", "09:00")),
            work_end=str(sched_sec.get("work_end", "17:00")),
            paused_until=sched_sec.get("paused_until"),
            pause_reason=sched_sec.get("pause_reason"),
        ),
        checkpoints=checkpoints,
        notifications=NotificationsConfig(
            enabled=bool(notif_sec.get("enabled", True)),
            snooze_minutes=int(notif_sec.get("snooze_minutes", 15)),
            max_reminders=int(notif_sec.get("max_reminders", 1)),
            terminal=str(notif_sec.get("terminal", "auto")),
            tmux_session=notif_sec.get("tmux_session"),
        ),
        accountability=AccountabilityConfig(
            stale_responsibility_days=int(acc_sec.get("stale_responsibility_days", 7)),
            stale_project_days=int(acc_sec.get("stale_project_days", 14)),
        ),
        privacy=PrivacyConfig(
            external_integrations=bool(priv_sec.get("external_integrations", False)),
        ),
    )
    validate_workspace_config(cfg)
    return cfg


def save_workspace_config(ws_paths: WorkspacePaths, config: WorkspaceConfig) -> Path:
    ws_paths.ensure_layout()
    return write_private_file(ws_paths.config_file, dump_workspace_config(config))


def with_paused(config: WorkspaceConfig, *, paused_until: str | None, reason: str | None) -> WorkspaceConfig:
    updated = replace(
        config,
        schedule=replace(config.schedule, paused_until=paused_until, pause_reason=reason),
    )
    validate_workspace_config(updated)
    return updated
