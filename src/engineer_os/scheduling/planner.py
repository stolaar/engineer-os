"""Timezone- and DST-aware checkpoint schedule evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo

from engineer_os.config import VALID_DAYS, WorkspaceConfig, parse_hhmm
from engineer_os.domain.models import WorkflowRun, WorkflowRunStatus


class ScheduleAction(StrEnum):
    NOTIFY = "notify"
    REMIND = "remind"
    MARK_MISSED = "mark_missed"
    SKIP_DISABLED = "skip_disabled"
    SKIP_PAUSED = "skip_paused"
    SKIP_NOT_WORKING_DAY = "skip_not_working_day"
    SKIP_OUTSIDE_WINDOW = "skip_outside_window"
    SKIP_ALREADY_DONE = "skip_already_done"
    SKIP_SNOOZED = "skip_snoozed"
    SKIP_REMINDER_LIMIT = "skip_reminder_limit"


@dataclass(frozen=True)
class ScheduleDecision:
    """Result of evaluating whether a checkpoint is currently actionable."""

    action: ScheduleAction
    reason: str
    scheduled_date: str
    scheduled_for_utc: datetime
    existing_run: WorkflowRun | None = None


def is_paused_at(config: WorkspaceConfig, now_utc: datetime) -> bool:
    """Return True if workspace notifications/triggers are currently paused."""
    raw = config.schedule.paused_until
    if not raw:
        return False
    if raw == "indefinite":
        return True
    tz = ZoneInfo(config.schedule.timezone)
    local_today = now_utc.astimezone(tz).date()
    if len(raw) == 10:
        return local_today <= date.fromisoformat(raw)
    until_dt = datetime.fromisoformat(raw)
    return now_utc < until_dt.astimezone(timezone.utc)


def resolve_local_wall_time(local_day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    """Resolve a wall-clock `HH:MM` on `local_day` in `tz`, handling DST gaps and folds safely."""
    parsed = parse_hhmm(hhmm)
    naive = datetime.combine(local_day, parsed)
    candidate_fold0 = naive.replace(tzinfo=tz, fold=0)
    roundtrip = candidate_fold0.astimezone(timezone.utc).astimezone(tz)
    # If the wall time fell inside a DST spring-forward gap, roundtrip shifts forward.
    if roundtrip.replace(tzinfo=None) != naive:
        return roundtrip.astimezone(timezone.utc)
    return candidate_fold0.astimezone(timezone.utc)


def evaluate_checkpoint(
    config: WorkspaceConfig,
    checkpoint_name: str,
    now_utc: datetime,
    existing_run: WorkflowRun | None,
    *,
    workflow_name: str = "professional-accountability",
) -> ScheduleDecision:
    """Deterministically decide what action (if any) a checkpoint trigger should take at `now_utc`."""
    if now_utc.tzinfo is None:
        raise ValueError("now_utc must be timezone-aware")
    now_utc = now_utc.astimezone(timezone.utc)
    tz = ZoneInfo(config.schedule.timezone)
    local_now = now_utc.astimezone(tz)
    local_day = local_now.date()
    day_abbr = VALID_DAYS[local_day.weekday()]

    cp = config.checkpoints.get(checkpoint_name)
    if cp is None:
        raise ValueError(f"Unknown checkpoint {checkpoint_name!r} in workspace {config.name!r}.")

    scheduled_for_utc = resolve_local_wall_time(local_day, cp.time, tz)
    date_str = local_day.isoformat()

    if workflow_name not in config.enabled_workflows or not cp.enabled:
        return ScheduleDecision(
            action=ScheduleAction.SKIP_DISABLED,
            reason=f"Checkpoint '{checkpoint_name}' or workflow '{workflow_name}' is disabled.",
            scheduled_date=date_str,
            scheduled_for_utc=scheduled_for_utc,
            existing_run=existing_run,
        )

    if is_paused_at(config, now_utc):
        return ScheduleDecision(
            action=ScheduleAction.SKIP_PAUSED,
            reason=f"Workspace paused until {config.schedule.paused_until}.",
            scheduled_date=date_str,
            scheduled_for_utc=scheduled_for_utc,
            existing_run=existing_run,
        )

    if day_abbr not in config.schedule.working_days or (cp.day and cp.day != day_abbr):
        return ScheduleDecision(
            action=ScheduleAction.SKIP_NOT_WORKING_DAY,
            reason=f"'{day_abbr}' is not a scheduled working day for '{checkpoint_name}'.",
            scheduled_date=date_str,
            scheduled_for_utc=scheduled_for_utc,
            existing_run=existing_run,
        )

    work_start_utc = resolve_local_wall_time(local_day, config.schedule.work_start, tz)
    work_end_utc = resolve_local_wall_time(local_day, config.schedule.work_end, tz)
    window_end_utc = scheduled_for_utc + timedelta(minutes=cp.window_minutes)
    if checkpoint_name != "shutdown":
        effective_start = max(scheduled_for_utc, work_start_utc)
        effective_end = min(window_end_utc, work_end_utc)
    else:
        effective_start = scheduled_for_utc
        effective_end = window_end_utc

    in_window = effective_start <= now_utc <= effective_end

    if existing_run is not None:
        if existing_run.status in (
            WorkflowRunStatus.COMPLETED,
            WorkflowRunStatus.SKIPPED,
            WorkflowRunStatus.IN_PROGRESS,
            WorkflowRunStatus.MISSED,
        ):
            return ScheduleDecision(
                action=ScheduleAction.SKIP_ALREADY_DONE,
                reason=f"Checkpoint '{checkpoint_name}' already {existing_run.status.value} for {date_str}.",
                scheduled_date=date_str,
                scheduled_for_utc=scheduled_for_utc,
                existing_run=existing_run,
            )

        if not in_window and now_utc > effective_end:
            return ScheduleDecision(
                action=ScheduleAction.MARK_MISSED,
                reason=f"Active window ended at {effective_end.isoformat()}; marking missed.",
                scheduled_date=date_str,
                scheduled_for_utc=scheduled_for_utc,
                existing_run=existing_run,
            )

        if existing_run.status == WorkflowRunStatus.SNOOZED:
            if existing_run.snooze_until:
                snooze_dt = datetime.fromisoformat(existing_run.snooze_until).astimezone(timezone.utc)
                if now_utc < snooze_dt:
                    return ScheduleDecision(
                        action=ScheduleAction.SKIP_SNOOZED,
                        reason=f"Snoozed until {existing_run.snooze_until}.",
                        scheduled_date=date_str,
                        scheduled_for_utc=scheduled_for_utc,
                        existing_run=existing_run,
                    )
            return ScheduleDecision(
                action=ScheduleAction.REMIND if existing_run.reminder_count < config.notifications.max_reminders else ScheduleAction.SKIP_REMINDER_LIMIT,
                reason="Snooze elapsed." if existing_run.reminder_count < config.notifications.max_reminders else "Reminder limit reached after snooze.",
                scheduled_date=date_str,
                scheduled_for_utc=scheduled_for_utc,
                existing_run=existing_run,
            )

        if existing_run.status == WorkflowRunStatus.NOTIFIED:
            if existing_run.reminder_count >= config.notifications.max_reminders:
                return ScheduleDecision(
                    action=ScheduleAction.SKIP_REMINDER_LIMIT,
                    reason=f"Maximum reminder count ({config.notifications.max_reminders}) already reached.",
                    scheduled_date=date_str,
                    scheduled_for_utc=scheduled_for_utc,
                    existing_run=existing_run,
                )
            return ScheduleDecision(
                action=ScheduleAction.REMIND,
                reason="Sending single follow-up reminder for unanswered checkpoint.",
                scheduled_date=date_str,
                scheduled_for_utc=scheduled_for_utc,
                existing_run=existing_run,
            )

    if not in_window:
        return ScheduleDecision(
            action=ScheduleAction.SKIP_OUTSIDE_WINDOW,
            reason=f"Current time is outside '{checkpoint_name}' active window.",
            scheduled_date=date_str,
            scheduled_for_utc=scheduled_for_utc,
            existing_run=existing_run,
        )

    return ScheduleDecision(
        action=ScheduleAction.NOTIFY,
        reason=f"Checkpoint '{checkpoint_name}' is due.",
        scheduled_date=date_str,
        scheduled_for_utc=scheduled_for_utc,
        existing_run=existing_run,
    )
