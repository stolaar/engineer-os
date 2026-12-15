"""Checkpoint trigger pipeline coordinating schedule checks, notifications, and workflow runs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from engineer_os.config import WorkspaceConfig
from engineer_os.domain.models import WorkflowRun, WorkflowRunStatus
from engineer_os.interaction.launcher import LaunchResult, TerminalLauncher
from engineer_os.interaction.notifications import NotificationRequest, NotificationResult, Notifier
from engineer_os.logging_utils import StructuredLogger
from engineer_os.scheduling.clock import Clock, SystemClock
from engineer_os.scheduling.planner import ScheduleAction, ScheduleDecision, evaluate_checkpoint
from engineer_os.storage.sqlite_store import WorkspaceStore


@dataclass(frozen=True)
class TriggerOutcome:
    decision: ScheduleDecision
    run: WorkflowRun | None
    notification: NotificationResult | None = None
    launch: LaunchResult | None = None


class CheckpointTriggerRunner:
    """Executes scheduled checkpoint triggers deterministically without invoking AI."""

    WORKFLOW_NAME = "professional-accountability"

    def __init__(
        self,
        config: WorkspaceConfig,
        store: WorkspaceStore,
        notifier: Notifier,
        launcher: TerminalLauncher,
        *,
        clock: Clock | None = None,
        logger: StructuredLogger | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.notifier = notifier
        self.launcher = launcher
        self.clock: Clock = clock or SystemClock()
        self.logger = logger

    def _build_notification_body(self, checkpoint: str, scheduled_date_str: str) -> str:
        from datetime import date

        snap = self.store.daily_snapshot(
            date.fromisoformat(scheduled_date_str),
            stale_days=self.config.accountability.stale_responsibility_days,
        )
        parts: list[str] = []
        attention_comm = len(snap.overdue_commitments) + len(snap.due_today_commitments)
        if checkpoint == "morning":
            parts.append("Your daily plan is ready to review.")
            if snap.unfinished_previous_objectives:
                parts.append(f"{len(snap.unfinished_previous_objectives)} carried objective(s) to decide.")
        elif checkpoint == "midday":
            parts.append("Midday course correction: check progress and priorities.")
        elif checkpoint == "shutdown":
            parts.append("Time for daily shutdown and tomorrow's first action.")
        else:
            parts.append(f"Checkpoint '{checkpoint}' is ready.")

        if attention_comm:
            parts.append(f"{attention_comm} commitment(s) require attention.")
        if snap.waiting_needing_followup:
            parts.append(f"{len(snap.waiting_needing_followup)} waiting item(s) due for follow-up.")
        return " ".join(parts)

    def _log(self, event: str, **fields: object) -> None:
        if self.logger is not None:
            self.logger.log(event, workspace=self.config.name, **fields)

    def trigger(
        self,
        checkpoint: str,
        *,
        dry_run: bool = False,
        allow_launch: bool = True,
    ) -> TriggerOutcome:
        now_utc = self.clock.now_utc()
        local_date_str = self.clock.today_local(self.config.schedule.timezone).isoformat()
        existing = self.store.get_workflow_run(self.WORKFLOW_NAME, checkpoint, local_date_str)
        decision = evaluate_checkpoint(
            self.config,
            checkpoint,
            now_utc,
            existing,
            workflow_name=self.WORKFLOW_NAME,
        )

        if decision.action == ScheduleAction.MARK_MISSED:
            if existing is not None and not dry_run:
                updated = self.store.update_workflow_run(
                    existing.id,
                    status=WorkflowRunStatus.MISSED,
                    clear_snooze=True,
                    actor="scheduler",
                )
                self._log("checkpoint_missed", checkpoint=checkpoint, run_id=updated.id)
                return TriggerOutcome(decision=decision, run=updated)
            return TriggerOutcome(decision=decision, run=existing)

        if decision.action not in (ScheduleAction.NOTIFY, ScheduleAction.REMIND):
            self._log(
                "checkpoint_skipped_trigger",
                checkpoint=checkpoint,
                action=decision.action.value,
                reason=decision.reason,
            )
            return TriggerOutcome(decision=decision, run=existing)

        if dry_run:
            return TriggerOutcome(decision=decision, run=existing)

        run, _ = self.store.get_or_create_workflow_run(
            self.WORKFLOW_NAME,
            checkpoint,
            decision.scheduled_date,
            decision.scheduled_for_utc.isoformat(),
            initial_status=WorkflowRunStatus.SCHEDULED,
            actor="scheduler",
        )

        if not self.config.notifications.enabled:
            self._log("notification_disabled", checkpoint=checkpoint, run_id=run.id)
            return TriggerOutcome(decision=decision, run=run)

        is_reminder = decision.action == ScheduleAction.REMIND
        title_label = checkpoint.capitalize()
        title = f"Engineer OS — {title_label} check-in" + (" (reminder)" if is_reminder else "")
        body = self._build_notification_body(checkpoint, decision.scheduled_date)
        req = NotificationRequest(
            title=title,
            body=body,
            fallback_command=f"eos --workspace {self.config.name} checkin {checkpoint}",
        )
        notif_result = self.notifier.send(req)

        # Record notification / reminder state first
        run = self.store.update_workflow_run(
            run.id,
            status=WorkflowRunStatus.NOTIFIED,
            increment_reminder=is_reminder,
            clear_snooze=True,
            actor="scheduler",
        )
        self._log(
            "checkpoint_notified",
            checkpoint=checkpoint,
            run_id=run.id,
            delivered=notif_result.delivered,
            action=notif_result.action_selected,
            reminder=is_reminder,
        )

        launch_result: LaunchResult | None = None
        if notif_result.action_selected == "skip":
            run = self.store.update_workflow_run(run.id, status=WorkflowRunStatus.SKIPPED, actor="user_notification")
        elif notif_result.action_selected == "snooze":
            snooze_until = (now_utc + timedelta(minutes=self.config.notifications.snooze_minutes)).isoformat()
            run = self.store.update_workflow_run(
                run.id,
                status=WorkflowRunStatus.SNOOZED,
                snooze_until=snooze_until,
                actor="user_notification",
            )
        elif notif_result.action_selected == "start":
            run = self.store.update_workflow_run(run.id, status=WorkflowRunStatus.IN_PROGRESS, actor="user_notification")
            if allow_launch and self.config.notifications.terminal != "none":
                launch_result = self.launcher.launch_checkin(
                    checkpoint,
                    self.config.name,
                    preference=self.config.notifications.terminal,
                    tmux_session=self.config.notifications.tmux_session,
                )

        return TriggerOutcome(
            decision=decision,
            run=run,
            notification=notif_result,
            launch=launch_result,
        )
