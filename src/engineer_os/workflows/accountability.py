"""Deterministic professional accountability service and manual check-ins."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from engineer_os.ai.context import ContextAssembler
from engineer_os.ai.operations import (
    OPERATION_RESPONSE_SCHEMA,
    OperationValidationError,
    ProposedOperation,
    apply_confirmed_operations,
    validate_operations,
)
from engineer_os.config import WorkspaceConfig
from engineer_os.domain.models import (
    ActivityKind,
    BlockerStatus,
    CommitmentStatus,
    Objective,
    ObjectiveRank,
    ObjectiveStatus,
    Priority,
    Provenance,
    WorkflowRun,
    WorkflowRunStatus,
)
from engineer_os.domain.validation import objective_outcome_hint, validate_iso_date
from engineer_os.paths import WorkspacePaths, write_private_file
from engineer_os.runtime.base import RuntimeAdapter
from engineer_os.scheduling.clock import Clock, SystemClock
from engineer_os.storage.sqlite_store import DailySnapshot, WorkspaceStore, serialize_dataclass


@dataclass
class ConsoleIO:
    """Injectable terminal I/O used by manual check-ins and confirmations."""

    read_line: Callable[[str], str]
    write_line: Callable[[str], None]

    @classmethod
    def stdio(cls) -> ConsoleIO:
        def _read(prompt: str) -> str:
            sys.stdout.write(prompt)
            sys.stdout.flush()
            line = sys.stdin.readline()
            return line.rstrip("\n") if line else ""

        def _write(text: str = "") -> None:
            sys.stdout.write(f"{text}\n")
            sys.stdout.flush()

        return cls(read_line=_read, write_line=_write)


def _prompt_yes_no(io: ConsoleIO, prompt: str, *, default: bool = False) -> bool:
    suffix = " [Y/n]: " if default else " [y/N]: "
    answer = io.read_line(f"{prompt}{suffix}").strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes")


class AccountabilityService:
    """Coordinates deterministic daily accountability queries, check-ins, and artifacts."""

    WORKFLOW_NAME = "professional-accountability"

    def __init__(
        self,
        config: WorkspaceConfig,
        ws_paths: WorkspacePaths,
        store: WorkspaceStore,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.ws_paths = ws_paths
        self.store = store
        self.clock: Clock = clock or SystemClock()

    def local_today(self) -> date:
        return self.clock.today_local(self.config.schedule.timezone)

    def snapshot_today(self, target_date: date | None = None) -> DailySnapshot:
        day = target_date or self.local_today()
        return self.store.daily_snapshot(day, stale_days=self.config.accountability.stale_responsibility_days)

    def format_today_summary(self, target_date: date | None = None) -> str:
        snap = self.snapshot_today(target_date)
        lines: list[str] = [f"Engineer OS — Today ({snap.local_date}, workspace: {self.config.name})"]

        lines.append("\nDaily Objectives:")
        if snap.today_objectives:
            for obj in snap.today_objectives:
                tag = "PRIMARY" if obj.rank == ObjectiveRank.PRIMARY else "secondary"
                action_note = f" | first action: {obj.first_action}" if obj.first_action else ""
                lines.append(f"  - [{obj.id}] ({tag}, {obj.status.value}) {obj.title}{action_note}")
        else:
            lines.append("  (none planned yet)")

        if snap.unfinished_previous_objectives:
            lines.append("\nUnfinished From Previous Days:")
            for obj in snap.unfinished_previous_objectives:
                lines.append(f"  - [{obj.id}] ({obj.target_date}, {obj.rank.value}) {obj.title}")

        lines.append("\nCommitments Requiring Attention:")
        attention_comm = list(snap.overdue_commitments) + list(snap.due_today_commitments)
        if attention_comm:
            for comm in snap.overdue_commitments:
                lines.append(f"  - [{comm.id}] OVERDUE ({comm.due_date}) to {comm.stakeholder}: {comm.title}")
            for comm in snap.due_today_commitments:
                lines.append(f"  - [{comm.id}] DUE TODAY to {comm.stakeholder}: {comm.title}")
        else:
            lines.append("  (none overdue or due today)")

        if snap.upcoming_commitments:
            lines.append(f"  + {len(snap.upcoming_commitments)} upcoming open commitment(s)")

        lines.append("\nWaiting Items Needing Follow-Up:")
        if snap.waiting_needing_followup:
            for item in snap.waiting_needing_followup:
                lines.append(
                    f"  - [{item.id}] follow-up {item.follow_up_date} (waiting on {item.owner}): {item.title}"
                )
        else:
            lines.append("  (none due for follow-up)")

        if snap.open_blockers:
            lines.append("\nOpen Blockers:")
            for blk in snap.open_blockers:
                esc = f" [escalation: {blk.owner_or_escalation}]" if blk.owner_or_escalation else ""
                lines.append(f"  - [{blk.id}] ({blk.status.value}) {blk.title}{esc}")

        if snap.open_risks:
            lines.append("\nActive Risks:")
            for risk in snap.open_risks:
                mit = f" | mitigation: {risk.mitigation_action}" if risk.mitigation_action else ""
                lines.append(f"  - [{risk.id}] ({risk.priority.value}) {risk.title}{mit}")

        lines.append(f"\nActive Responsibilities ({len(snap.active_responsibilities)}):")
        if snap.active_responsibilities:
            stale_ids = {r.id for r in snap.stale_responsibilities}
            for resp in snap.active_responsibilities:
                stale_mark = " [stale]" if resp.id in stale_ids else ""
                nxt = f" | next: {resp.next_action}" if resp.next_action else " | next: (none)"
                lines.append(f"  - [{resp.id}] ({resp.priority.value}){stale_mark} {resp.title}{nxt}")
        else:
            lines.append("  (none recorded)")

        return "\n".join(lines)

    def snapshot_as_dict(self, target_date: date | None = None) -> dict[str, Any]:
        snap = self.snapshot_today(target_date)
        return {
            "workspace": self.config.name,
            "local_date": snap.local_date,
            "today_objectives": [serialize_dataclass(o) for o in snap.today_objectives],
            "unfinished_previous_objectives": [serialize_dataclass(o) for o in snap.unfinished_previous_objectives],
            "overdue_commitments": [serialize_dataclass(c) for c in snap.overdue_commitments],
            "due_today_commitments": [serialize_dataclass(c) for c in snap.due_today_commitments],
            "upcoming_commitments": [serialize_dataclass(c) for c in snap.upcoming_commitments],
            "waiting_needing_followup": [serialize_dataclass(w) for w in snap.waiting_needing_followup],
            "all_open_waiting": [serialize_dataclass(w) for w in snap.all_open_waiting],
            "open_blockers": [serialize_dataclass(b) for b in snap.open_blockers],
            "open_risks": [serialize_dataclass(r) for r in snap.open_risks],
            "active_responsibilities": [serialize_dataclass(r) for r in snap.active_responsibilities],
            "stale_responsibilities": [serialize_dataclass(r) for r in snap.stale_responsibilities],
            "recent_activities": [serialize_dataclass(a) for a in snap.recent_activities],
        }

    def render_daily_markdown(
        self,
        local_date: date,
        *,
        summary_note: str | None = None,
        tomorrow_first_action: str | None = None,
    ) -> str:
        snap = self.snapshot_today(local_date)
        lines: list[str] = [
            f"# Daily Accountability Summary — {snap.local_date}",
            "",
            f"- Workspace: `{self.config.name}`",
            f"- Timezone: `{self.config.schedule.timezone}`",
            "",
            "## Objectives",
        ]
        if snap.today_objectives:
            for obj in snap.today_objectives:
                lines.append(f"- [{obj.status.value}] ({obj.rank.value}) {obj.title} (`{obj.id}`)")
                if obj.first_action:
                    lines.append(f"  - First action: {obj.first_action}")
        else:
            lines.append("- None recorded for this date.")

        lines.extend(["", "## Commitments Due or Overdue"])
        attention = list(snap.overdue_commitments) + list(snap.due_today_commitments)
        if attention:
            for comm in attention:
                due_txt = comm.due_date or "unscheduled"
                lines.append(f"- `{comm.id}` to **{comm.stakeholder}** (due {due_txt}): {comm.title}")
        else:
            lines.append("- None overdue or due today.")

        lines.extend(["", "## Waiting Items Requiring Follow-Up"])
        if snap.waiting_needing_followup:
            for item in snap.waiting_needing_followup:
                lines.append(
                    f"- `{item.id}` waiting on **{item.owner}** (follow-up {item.follow_up_date}): {item.title}"
                )
        else:
            lines.append("- None due for follow-up.")

        lines.extend(["", "## Open Blockers & Risks"])
        if snap.open_blockers or snap.open_risks:
            for blk in snap.open_blockers:
                lines.append(f"- Blocker `{blk.id}` ({blk.status.value}): {blk.title}")
            for risk in snap.open_risks:
                lines.append(f"- Risk `{risk.id}` ({risk.priority.value}): {risk.title}")
        else:
            lines.append("- None open.")

        if summary_note:
            lines.extend(["", "## Shutdown Notes", summary_note])
        if tomorrow_first_action:
            lines.extend(["", "## Next Working Day — First Meaningful Action", tomorrow_first_action])

        lines.append("")
        return "\n".join(lines)

    def write_daily_artifact(
        self,
        local_date: date,
        *,
        summary_note: str | None = None,
        tomorrow_first_action: str | None = None,
    ) -> Path:
        content = self.render_daily_markdown(
            local_date,
            summary_note=summary_note,
            tomorrow_first_action=tomorrow_first_action,
        )
        artifact = self.ws_paths.daily_dir / f"{local_date.isoformat()}.md"
        return write_private_file(artifact, content)

    def _begin_checkpoint_run(self, checkpoint: str, target_date: date) -> WorkflowRun:
        scheduled_for = self.clock.now_local(self.config.schedule.timezone).isoformat()
        run, _ = self.store.get_or_create_workflow_run(
            self.WORKFLOW_NAME,
            checkpoint,
            target_date.isoformat(),
            scheduled_for,
            initial_status=WorkflowRunStatus.IN_PROGRESS,
            actor="user",
        )
        if run.status in (
            WorkflowRunStatus.SCHEDULED,
            WorkflowRunStatus.NOTIFIED,
            WorkflowRunStatus.SNOOZED,
            WorkflowRunStatus.MISSED,
        ):
            run = self.store.update_workflow_run(
                run.id,
                status=WorkflowRunStatus.IN_PROGRESS,
                clear_snooze=True,
                actor="user",
            )
        return run

    def run_manual_morning_checkin(self, io: ConsoleIO, *, target_date: date | None = None) -> WorkflowRun:
        day = target_date or self.local_today()
        date_str = day.isoformat()
        run = self._begin_checkpoint_run("morning", day)
        snap = self.snapshot_today(day)

        io.write_line(self.format_today_summary(day))
        io.write_line("\n--- Morning Planning ---")

        for prev in snap.unfinished_previous_objectives:
            choice = io.read_line(
                f"Carry forward unfinished objective '{prev.title}' ({prev.target_date})? [y]es / [d]rop / [s]kip: "
            ).strip().lower()
            if choice in ("y", "yes"):
                self.store.carry_forward_objective(prev.id, date_str, actor="morning_checkin")
                io.write_line("  Carried forward to today.")
            elif choice in ("d", "drop"):
                self.store.transition_objective(prev.id, ObjectiveStatus.DROPPED, actor="morning_checkin")
                io.write_line("  Marked dropped.")

        today_primary = [
            o
            for o in self.store.list_objectives(target_date=date_str)
            if o.rank == ObjectiveRank.PRIMARY and o.status in (ObjectiveStatus.PLANNED, ObjectiveStatus.IN_PROGRESS)
        ]
        if not today_primary:
            title = io.read_line("Primary objective for today (leave blank to skip): ").strip()
            if title:
                hint = objective_outcome_hint(title)
                if hint:
                    io.write_line(f"  Note: {hint}")
                    revised = io.read_line("  Revise wording (or press Enter to keep): ").strip()
                    if revised:
                        title = revised
                first_action = io.read_line("Concrete first action (optional): ").strip() or None
                created = self.store.create_objective(
                    title,
                    date_str,
                    rank=ObjectiveRank.PRIMARY,
                    first_action=first_action,
                    actor="morning_checkin",
                )
                io.write_line(f"  Confirmed primary objective [{created.id}]: {created.title}")
        else:
            io.write_line(f"Primary objective already set: [{today_primary[0].id}] {today_primary[0].title}")

        while _prompt_yes_no(io, "Add a secondary objective for today?", default=False):
            sec_title = io.read_line("Secondary objective: ").strip()
            if not sec_title:
                break
            created = self.store.create_objective(
                sec_title,
                date_str,
                rank=ObjectiveRank.SECONDARY,
                actor="morning_checkin",
            )
            io.write_line(f"  Added secondary objective [{created.id}]: {created.title}")

        artifact = self.write_daily_artifact(day)
        if run.status != WorkflowRunStatus.COMPLETED:
            run = self.store.update_workflow_run(
                run.id,
                status=WorkflowRunStatus.COMPLETED,
                artifact_path=str(artifact),
                actor="morning_checkin",
            )
        io.write_line(f"\nMorning plan confirmed. Summary saved to {artifact}")
        return run

    def run_manual_midday_checkin(self, io: ConsoleIO, *, target_date: date | None = None) -> WorkflowRun:
        day = target_date or self.local_today()
        date_str = day.isoformat()
        run = self._begin_checkpoint_run("midday", day)
        snap = self.snapshot_today(day)

        io.write_line(f"\n--- Midday Course Correction ({date_str}) ---")
        primaries = [o for o in snap.today_objectives if o.rank == ObjectiveRank.PRIMARY]
        if primaries:
            primary = primaries[0]
            io.write_line(f"Primary objective [{primary.id}] ({primary.status.value}): {primary.title}")
            if primary.status in (ObjectiveStatus.PLANNED, ObjectiveStatus.IN_PROGRESS):
                status_choice = io.read_line(
                    "Status check — [p]rogress made / [d]isplaced by interruption / [c]ompleted / [Enter] unchanged: "
                ).strip().lower()
                if status_choice in ("p", "progress"):
                    if primary.status == ObjectiveStatus.PLANNED:
                        self.store.transition_objective(primary.id, ObjectiveStatus.IN_PROGRESS, actor="midday_checkin")
                    note = io.read_line("Brief progress note (optional): ").strip()
                    if note:
                        self.store.record_activity(
                            note, kind=ActivityKind.PROGRESS, objective_id=primary.id, actor="midday_checkin"
                        )
                elif status_choice in ("c", "completed"):
                    self.store.transition_objective(primary.id, ObjectiveStatus.COMPLETED, actor="midday_checkin")
                elif status_choice in ("d", "displaced"):
                    reason = io.read_line("What displaced it? (recorded neutrally as interruption): ").strip()
                    if reason:
                        self.store.record_activity(
                            reason,
                            kind=ActivityKind.INTERRUPTION,
                            objective_id=primary.id,
                            actor="midday_checkin",
                        )
                    action = io.read_line("Decision — [r]esume later / [n]ew primary / [Enter] keep: ").strip().lower()
                    if action in ("n", "new"):
                        self.store.transition_objective(primary.id, ObjectiveStatus.DROPPED, actor="midday_checkin")
                        new_title = io.read_line("Revised primary objective: ").strip()
                        if new_title:
                            self.store.create_objective(
                                new_title, date_str, rank=ObjectiveRank.PRIMARY, actor="midday_checkin"
                            )
        else:
            io.write_line("No primary objective set yet for today.")

        if snap.overdue_commitments or snap.due_today_commitments:
            io.write_line("\nCommitments due or overdue:")
            for comm in (*snap.overdue_commitments, *snap.due_today_commitments):
                io.write_line(f"  - [{comm.id}] to {comm.stakeholder}: {comm.title} (due {comm.due_date})")

        if _prompt_yes_no(io, "Record a new blocker requiring attention or escalation?", default=False):
            blk_title = io.read_line("Blocker summary: ").strip()
            if blk_title:
                esc = io.read_line("Owner or escalation target (optional): ").strip() or None
                self.store.create_blocker(blk_title, owner_or_escalation=esc, actor="midday_checkin")

        artifact = self.write_daily_artifact(day)
        if run.status != WorkflowRunStatus.COMPLETED:
            run = self.store.update_workflow_run(
                run.id,
                status=WorkflowRunStatus.COMPLETED,
                artifact_path=str(artifact),
                actor="midday_checkin",
            )
        io.write_line("Midday course correction recorded.")
        return run

    def run_manual_shutdown_checkin(self, io: ConsoleIO, *, target_date: date | None = None) -> WorkflowRun:
        day = target_date or self.local_today()
        date_str = day.isoformat()
        run = self._begin_checkpoint_run("shutdown", day)
        snap = self.snapshot_today(day)

        io.write_line(f"\n--- Daily Shutdown ({date_str}) ---")
        for obj in snap.today_objectives:
            if obj.status in (ObjectiveStatus.PLANNED, ObjectiveStatus.IN_PROGRESS):
                ans = io.read_line(
                    f"Objective [{obj.id}] '{obj.title}' — [c]ompleted / [f]orward later / [d]rop / [Enter] leave open: "
                ).strip().lower()
                if ans in ("c", "completed"):
                    self.store.transition_objective(obj.id, ObjectiveStatus.COMPLETED, actor="shutdown_checkin")
                elif ans in ("d", "drop"):
                    self.store.transition_objective(obj.id, ObjectiveStatus.DROPPED, actor="shutdown_checkin")
                elif ans in ("f", "forward"):
                    next_day = validate_iso_date(
                        io.read_line("Target date (YYYY-MM-DD, blank to keep for next morning review): ").strip()
                        or None,
                        "target_date",
                    )
                    if next_day:
                        self.store.carry_forward_objective(obj.id, next_day, actor="shutdown_checkin")

        accomplished = io.read_line("Anything key accomplished today to log? (optional): ").strip()
        if accomplished:
            self.store.record_activity(accomplished, kind=ActivityKind.PROGRESS, actor="shutdown_checkin")

        if _prompt_yes_no(io, "Did any new commitment to someone emerge today?", default=False):
            c_title = io.read_line("Commitment title: ").strip()
            c_who = io.read_line("Stakeholder: ").strip()
            c_due = io.read_line("Due date (YYYY-MM-DD, optional): ").strip() or None
            if c_title and c_who:
                self.store.create_commitment(c_title, c_who, due_date=c_due, actor="shutdown_checkin")

        tomorrow_first = io.read_line("First meaningful action for your next working day (optional): ").strip() or None
        summary_note = io.read_line("Closing note for today (optional): ").strip() or None

        artifact = self.write_daily_artifact(
            day,
            summary_note=summary_note,
            tomorrow_first_action=tomorrow_first,
        )
        if run.status != WorkflowRunStatus.COMPLETED:
            run = self.store.update_workflow_run(
                run.id,
                status=WorkflowRunStatus.COMPLETED,
                artifact_path=str(artifact),
                notes=tomorrow_first,
                actor="shutdown_checkin",
            )
        io.write_line(f"Daily shutdown complete. Summary saved to {artifact}")
        return run

    def capture_deterministic(
        self,
        text: str,
        *,
        kind: str = "activity",
        stakeholder: str | None = None,
        owner: str | None = None,
        due_date: str | None = None,
        follow_up_date: str | None = None,
        priority: Priority = Priority.MEDIUM,
        io: ConsoleIO | None = None,
        auto_confirm: bool = False,
    ) -> dict[str, Any]:
        """Deterministically capture an item without invoking AI, confirming before write unless auto_confirm."""
        if io is not None and not auto_confirm:
            io.write_line(f"Proposed deterministic capture ({kind}): {text}")
            if not _prompt_yes_no(io, "Confirm save?", default=True):
                return {"confirmed": False, "created": None}

        created: Any
        if kind == "commitment":
            who = stakeholder or (io.read_line("Stakeholder: ").strip() if io else "")
            created = self.store.create_commitment(
                text,
                who,
                due_date=due_date,
                follow_up_date=follow_up_date,
                priority=priority,
                provenance=Provenance.USER_CAPTURED,
                actor="capture",
            )
        elif kind == "waiting":
            who = owner or (io.read_line("Waiting on (owner/team): ").strip() if io else "")
            created = self.store.create_waiting_item(
                text,
                who,
                follow_up_date=follow_up_date,
                due_date=due_date,
                priority=priority,
                provenance=Provenance.USER_CAPTURED,
                actor="capture",
            )
        elif kind == "responsibility":
            created = self.store.create_responsibility(
                text, priority=priority, provenance=Provenance.USER_CAPTURED, actor="capture"
            )
        elif kind == "blocker":
            created = self.store.create_blocker(
                text,
                owner_or_escalation=owner or stakeholder,
                priority=priority,
                provenance=Provenance.USER_CAPTURED,
                actor="capture",
            )
        elif kind == "risk":
            created = self.store.create_risk(
                text,
                follow_up_date=follow_up_date,
                priority=priority,
                provenance=Provenance.USER_CAPTURED,
                actor="capture",
            )
        elif kind == "objective":
            target = due_date or self.local_today().isoformat()
            created = self.store.create_objective(
                text, target, provenance=Provenance.USER_CAPTURED, actor="capture"
            )
        else:
            created = self.store.record_activity(
                text, kind=ActivityKind.NOTE, provenance=Provenance.USER_CAPTURED, actor="capture"
            )

        return {"confirmed": True, "kind": kind, "created": serialize_dataclass(created)}

    def _confirm_proposed_operations(
        self,
        io: ConsoleIO,
        operations: tuple[ProposedOperation, ...],
        *,
        auto_confirm: bool = False,
    ) -> list[ProposedOperation]:
        if not operations:
            return []
        io.write_line("\nProposed workspace updates:")
        for idx, op in enumerate(operations, start=1):
            io.write_line(f"  {idx}. {op.summary_line()}")
        if auto_confirm:
            return list(operations)
        choice = io.read_line("Apply proposed updates? [y]es all / [n]o / comma-separated numbers: ").strip().lower()
        if choice in ("y", "yes"):
            return list(operations)
        if choice in ("", "n", "no"):
            return []
        selected: list[ProposedOperation] = []
        for token in choice.split(","):
            token = token.strip()
            if token.isdigit():
                pos = int(token)
                if 1 <= pos <= len(operations):
                    selected.append(operations[pos - 1])
        return selected

    def capture_with_ai(
        self,
        text: str,
        runtime: RuntimeAdapter | None,
        *,
        io: ConsoleIO,
        fallback_kind: str = "activity",
        stakeholder: str | None = None,
        owner: str | None = None,
        due_date: str | None = None,
        follow_up_date: str | None = None,
        priority: Priority = Priority.MEDIUM,
        auto_confirm: bool = False,
    ) -> dict[str, Any]:
        """Interpret natural-language capture via AI runtime, falling back gracefully on failure."""
        if runtime is None:
            return self.capture_deterministic(
                text,
                kind=fallback_kind,
                stakeholder=stakeholder,
                owner=owner,
                due_date=due_date,
                follow_up_date=follow_up_date,
                priority=priority,
                io=None if auto_confirm else io,
                auto_confirm=auto_confirm,
            )

        info = runtime.detect()
        if not info.available or not info.capabilities.supports_non_interactive:
            io.write_line(f"AI runtime unavailable ({info.detail}); using deterministic capture.")
            return self.capture_deterministic(
                text,
                kind=fallback_kind,
                stakeholder=stakeholder,
                owner=owner,
                due_date=due_date,
                follow_up_date=follow_up_date,
                priority=priority,
                io=None if auto_confirm else io,
                auto_confirm=auto_confirm,
            )

        day = self.local_today()
        assembler = ContextAssembler(self.config, self.ws_paths, self.store)
        ctx = assembler.assemble("capture", day, user_input=text)
        result = runtime.run_non_interactive(
            ctx.prompt,
            json_schema=OPERATION_RESPONSE_SCHEMA,
            model=self.config.agent.model,
            timeout_seconds=self.config.agent.timeout_seconds,
            cwd=self.ws_paths.root_dir,
        )
        if not result.ok or result.parsed_json is None:
            io.write_line(
                f"AI runtime did not complete ({result.error or 'unknown error'}); falling back to deterministic capture."
            )
            return self.capture_deterministic(
                text,
                kind=fallback_kind,
                stakeholder=stakeholder,
                owner=owner,
                due_date=due_date,
                follow_up_date=follow_up_date,
                priority=priority,
                io=None if auto_confirm else io,
                auto_confirm=auto_confirm,
            )

        try:
            proposal = validate_operations(result.parsed_json, self.store, default_date=day)
        except OperationValidationError as exc:
            io.write_line(f"Rejected invalid AI proposal ({exc}); falling back to deterministic capture.")
            return self.capture_deterministic(
                text,
                kind=fallback_kind,
                stakeholder=stakeholder,
                owner=owner,
                due_date=due_date,
                follow_up_date=follow_up_date,
                priority=priority,
                io=None if auto_confirm else io,
                auto_confirm=auto_confirm,
            )

        io.write_line(f"\n[{runtime.name}] {proposal.assistant_message}")
        for q in proposal.questions:
            io.write_line(f"  ? {q}")

        confirmed = self._confirm_proposed_operations(io, proposal.operations, auto_confirm=auto_confirm)
        if not confirmed:
            return {"confirmed": False, "ai_used": True, "applied": []}

        applied = apply_confirmed_operations(confirmed, self.store)
        return {
            "confirmed": True,
            "ai_used": True,
            "applied": [{"op": a.op, "id": a.entity_id, "detail": a.detail} for a in applied],
        }

    def run_ai_checkin(
        self,
        checkpoint: str,
        runtime: RuntimeAdapter | None,
        io: ConsoleIO,
        *,
        interactive: bool = False,
        user_note: str | None = None,
        target_date: date | None = None,
    ) -> WorkflowRun:
        """Run an AI-assisted checkpoint with graceful fallback to deterministic manual flow."""
        day = target_date or self.local_today()
        manual_map = {
            "morning": self.run_manual_morning_checkin,
            "midday": self.run_manual_midday_checkin,
            "shutdown": self.run_manual_shutdown_checkin,
        }
        if runtime is None:
            return manual_map[checkpoint](io, target_date=day)

        info = runtime.detect()
        if not info.available:
            io.write_line(f"AI runtime '{runtime.name}' unavailable ({info.detail}); using deterministic check-in.")
            return manual_map[checkpoint](io, target_date=day)

        assembler = ContextAssembler(self.config, self.ws_paths, self.store)
        ctx = assembler.assemble(checkpoint, day, user_input=user_note)

        if interactive:
            if not info.capabilities.supports_interactive:
                io.write_line(f"AI runtime '{runtime.name}' does not support interactive mode; using deterministic check-in.")
                return manual_map[checkpoint](io, target_date=day)
            run = self._begin_checkpoint_run(checkpoint, day)
            rc = runtime.run_interactive(
                ctx.prompt,
                model=self.config.agent.model,
                cwd=self.ws_paths.root_dir,
            )
            if rc != 0:
                io.write_line(f"Interactive AI session exited with {rc}; continuing with deterministic confirmation.")
            return manual_map[checkpoint](io, target_date=day) if run.status != WorkflowRunStatus.COMPLETED else run

        if not info.capabilities.supports_non_interactive:
            return manual_map[checkpoint](io, target_date=day)

        result = runtime.run_non_interactive(
            ctx.prompt,
            json_schema=OPERATION_RESPONSE_SCHEMA,
            model=self.config.agent.model,
            timeout_seconds=self.config.agent.timeout_seconds,
            cwd=self.ws_paths.root_dir,
        )
        if not result.ok or result.parsed_json is None:
            io.write_line(
                f"AI runtime unavailable or failed ({result.error or 'error'}); falling back to deterministic check-in."
            )
            return manual_map[checkpoint](io, target_date=day)

        try:
            proposal = validate_operations(result.parsed_json, self.store, default_date=day)
        except OperationValidationError as exc:
            io.write_line(f"Rejected invalid AI proposal ({exc}); falling back to deterministic check-in.")
            return manual_map[checkpoint](io, target_date=day)

        io.write_line(f"\n[{runtime.name} mentor] {proposal.assistant_message}")
        for q in proposal.questions:
            io.write_line(f"  ? {q}")
        confirmed = self._confirm_proposed_operations(io, proposal.operations)
        if confirmed:
            applied = apply_confirmed_operations(confirmed, self.store)
            for item in applied:
                io.write_line(f"  Applied {item.op} -> [{item.entity_id}] {item.detail}")

        return manual_map[checkpoint](io, target_date=day)
