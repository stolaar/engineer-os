"""SQLite workspace store with transactional updates, audit trail, and deterministic queries."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from engineer_os.domain.models import (
    Action,
    ActionStatus,
    Activity,
    ActivityKind,
    AuditEntry,
    Blocker,
    BlockerStatus,
    Commitment,
    CommitmentStatus,
    Decision,
    DecisionStatus,
    Objective,
    ObjectiveRank,
    ObjectiveStatus,
    Priority,
    Project,
    ProjectStatus,
    Provenance,
    Reflection,
    ReflectionPeriod,
    Responsibility,
    ResponsibilityStatus,
    Risk,
    RiskStatus,
    WaitingItem,
    WaitingStatus,
    WorkflowRun,
    WorkflowRunStatus,
)
from engineer_os.domain.validation import (
    DomainValidationError,
    normalize_optional_text,
    require_non_empty,
    validate_iso_date,
    validate_iso_datetime,
    validate_reflection_adjustments,
    validate_transition,
)
from engineer_os.paths import ensure_private_dir
from engineer_os.scheduling.clock import Clock, SystemClock
from engineer_os.storage.migrations import apply_migrations


class StorageError(RuntimeError):
    """Raised when persistent storage cannot be read, migrated, or updated."""


@dataclass(frozen=True)
class DailySnapshot:
    """Deterministic workspace snapshot for a given local working date."""

    local_date: str
    active_responsibilities: tuple[Responsibility, ...]
    stale_responsibilities: tuple[Responsibility, ...]
    active_projects: tuple[Project, ...]
    today_objectives: tuple[Objective, ...]
    unfinished_previous_objectives: tuple[Objective, ...]
    overdue_commitments: tuple[Commitment, ...]
    due_today_commitments: tuple[Commitment, ...]
    upcoming_commitments: tuple[Commitment, ...]
    waiting_needing_followup: tuple[WaitingItem, ...]
    all_open_waiting: tuple[WaitingItem, ...]
    open_blockers: tuple[Blocker, ...]
    open_risks: tuple[Risk, ...]
    recent_activities: tuple[Activity, ...]


@dataclass(frozen=True)
class BehavioralIndicators:
    """Non-evaluative personal habit indicators over a date window."""

    since_date: str
    until_date: str
    checkpoints_completed: int
    checkpoints_skipped: int
    checkpoints_missed: int
    commitments_fulfilled: int
    commitments_open: int
    commitments_overdue: int
    objectives_completed: int
    objectives_carried_forward: int
    responsibilities_active: int
    responsibilities_with_next_action: int


class WorkspaceStore:
    """Single-source-of-truth SQLite store for an isolated Engineer OS workspace."""

    def __init__(self, db_path: Path, clock: Clock | None = None) -> None:
        self.db_path = db_path
        self.clock: Clock = clock or SystemClock()
        ensure_private_dir(db_path.parent)
        self._initialize()

    def _now_iso(self) -> str:
        return self.clock.now_utc().isoformat()

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:8]}"

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            yield conn
        except sqlite3.Error as exc:
            raise StorageError(f"Database operation failed on {self.db_path}: {exc}") from exc
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._connect() as conn:
            apply_migrations(conn, self._now_iso())
        if self.db_path.exists():
            self.db_path.chmod(0o600)

    def schema_version(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
            return int(row[0]) if row else 0

    def check_integrity(self) -> tuple[bool, str]:
        with self._connect() as conn:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            message = str(row[0]) if row else "unknown"
            return (message == "ok", message)

    def _record_audit(
        self,
        conn: sqlite3.Connection,
        entity_type: str,
        entity_id: str,
        action: str,
        actor: str,
        details: dict[str, Any],
        created_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_log (entity_type, entity_id, action, actor, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (entity_type, entity_id, action, actor, json.dumps(details, sort_keys=True), created_at),
        )

    def _ensure_fk_exists(self, conn: sqlite3.Connection, table: str, item_id: str | None, label: str) -> None:
        if item_id is None:
            return
        row = conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            raise DomainValidationError(f"Referenced {label} does not exist: {item_id!r}.")

    # --- Row mappers ---

    @staticmethod
    def _row_to_responsibility(row: sqlite3.Row) -> Responsibility:
        return Responsibility(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            status=ResponsibilityStatus(row["status"]),
            priority=Priority(row["priority"]),
            next_action=row["next_action"],
            last_meaningful_progress_at=row["last_meaningful_progress_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> Project:
        return Project(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            status=ProjectStatus(row["status"]),
            priority=Priority(row["priority"]),
            responsibility_id=row["responsibility_id"],
            acceptance_criteria=row["acceptance_criteria"],
            next_action=row["next_action"],
            last_meaningful_progress_at=row["last_meaningful_progress_at"],
            last_stakeholder_update_at=row["last_stakeholder_update_at"],
            due_date=row["due_date"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_commitment(row: sqlite3.Row) -> Commitment:
        return Commitment(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            stakeholder=row["stakeholder"],
            status=CommitmentStatus(row["status"]),
            priority=Priority(row["priority"]),
            due_date=row["due_date"],
            follow_up_date=row["follow_up_date"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_waiting(row: sqlite3.Row) -> WaitingItem:
        return WaitingItem(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            owner=row["owner"],
            status=WaitingStatus(row["status"]),
            priority=Priority(row["priority"]),
            follow_up_date=row["follow_up_date"],
            due_date=row["due_date"],
            last_followed_up_at=row["last_followed_up_at"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            resolved_at=row["resolved_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_objective(row: sqlite3.Row) -> Objective:
        return Objective(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            target_date=row["target_date"],
            rank=ObjectiveRank(row["rank"]),
            status=ObjectiveStatus(row["status"]),
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            carried_from_id=row["carried_from_id"],
            first_action=row["first_action"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_action(row: sqlite3.Row) -> Action:
        return Action(
            id=row["id"],
            title=row["title"],
            status=ActionStatus(row["status"]),
            priority=Priority(row["priority"]),
            due_date=row["due_date"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            objective_id=row["objective_id"],
            risk_id=row["risk_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_blocker(row: sqlite3.Row) -> Blocker:
        return Blocker(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            status=BlockerStatus(row["status"]),
            priority=Priority(row["priority"]),
            owner_or_escalation=row["owner_or_escalation"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            objective_id=row["objective_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            resolved_at=row["resolved_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_risk(row: sqlite3.Row) -> Risk:
        return Risk(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            status=RiskStatus(row["status"]),
            priority=Priority(row["priority"]),
            mitigation_action=row["mitigation_action"],
            follow_up_date=row["follow_up_date"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            closed_at=row["closed_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_decision(row: sqlite3.Row) -> Decision:
        return Decision(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            status=DecisionStatus(row["status"]),
            stakeholders=row["stakeholders"],
            decided_at=row["decided_at"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_activity(row: sqlite3.Row) -> Activity:
        return Activity(
            id=row["id"],
            summary=row["summary"],
            kind=ActivityKind(row["kind"]),
            occurred_at=row["occurred_at"],
            responsibility_id=row["responsibility_id"],
            project_id=row["project_id"],
            objective_id=row["objective_id"],
            created_at=row["created_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_reflection(row: sqlite3.Row) -> Reflection:
        return Reflection(
            id=row["id"],
            period=ReflectionPeriod(row["period"]),
            period_start=row["period_start"],
            period_end=row["period_end"],
            observations=row["observations"],
            adjustments=tuple(json.loads(row["adjustments_json"])),
            created_at=row["created_at"],
            provenance=Provenance(row["provenance"]),
        )

    @staticmethod
    def _row_to_workflow_run(row: sqlite3.Row) -> WorkflowRun:
        return WorkflowRun(
            id=row["id"],
            workflow=row["workflow"],
            checkpoint=row["checkpoint"],
            scheduled_date=row["scheduled_date"],
            scheduled_for=row["scheduled_for"],
            status=WorkflowRunStatus(row["status"]),
            reminder_count=int(row["reminder_count"]),
            snooze_until=row["snooze_until"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            artifact_path=row["artifact_path"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # --- Responsibilities ---

    def create_responsibility(
        self,
        title: str,
        *,
        description: str = "",
        priority: Priority = Priority.MEDIUM,
        next_action: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Responsibility:
        clean_title = require_non_empty(title, "title")
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_next = normalize_optional_text(next_action, "next_action")
        now = self._now_iso()
        item_id = self._new_id("resp")
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO responsibilities (
                    id, title, description, status, priority, next_action,
                    last_meaningful_progress_at, created_at, updated_at, completed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    ResponsibilityStatus.ACTIVE.value,
                    priority.value,
                    clean_next,
                    None,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(
                conn, "responsibility", item_id, "create", actor, {"title": clean_title, "priority": priority.value}, now
            )
        return self.get_responsibility(item_id)

    def get_responsibility(self, item_id: str) -> Responsibility:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM responsibilities WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Responsibility not found: {item_id!r}.")
            return self._row_to_responsibility(row)

    def list_responsibilities(self, *, status: ResponsibilityStatus | None = None) -> list[Responsibility]:
        query = "SELECT * FROM responsibilities"
        params: tuple[str, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status.value,)
        query += " ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, created_at ASC"
        with self._connect() as conn:
            return [self._row_to_responsibility(r) for r in conn.execute(query, params).fetchall()]

    def update_responsibility(
        self,
        item_id: str,
        *,
        status: ResponsibilityStatus | None = None,
        priority: Priority | None = None,
        next_action: str | None = None,
        description: str | None = None,
        record_progress_now: bool = False,
        actor: str = "user",
    ) -> Responsibility:
        existing = self.get_responsibility(item_id)
        now = self._now_iso()
        target_status = status or existing.status
        validate_transition("responsibility", existing.status, target_status)
        completed_at = existing.completed_at
        if target_status == ResponsibilityStatus.COMPLETED and existing.completed_at is None:
            completed_at = now
        elif target_status == ResponsibilityStatus.ACTIVE:
            completed_at = None

        last_progress = now if record_progress_now else existing.last_meaningful_progress_at
        new_priority = priority or existing.priority
        new_next = (
            normalize_optional_text(next_action, "next_action") if next_action is not None else existing.next_action
        )
        new_desc = (
            normalize_optional_text(description, "description") or ""
            if description is not None
            else existing.description
        )
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE responsibilities
                SET status = ?, priority = ?, next_action = ?, description = ?,
                    last_meaningful_progress_at = ?, updated_at = ?, completed_at = ?
                WHERE id = ?
                """,
                (
                    target_status.value,
                    new_priority.value,
                    new_next,
                    new_desc,
                    last_progress,
                    now,
                    completed_at,
                    item_id,
                ),
            )
            self._record_audit(
                conn,
                "responsibility",
                item_id,
                "update",
                actor,
                {"status": target_status.value, "record_progress": record_progress_now},
                now,
            )
        return self.get_responsibility(item_id)

    # --- Projects ---

    def create_project(
        self,
        title: str,
        *,
        description: str = "",
        priority: Priority = Priority.MEDIUM,
        responsibility_id: str | None = None,
        acceptance_criteria: str | None = None,
        next_action: str | None = None,
        due_date: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Project:
        clean_title = require_non_empty(title, "title")
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_due = validate_iso_date(due_date, "due_date")
        clean_next = normalize_optional_text(next_action, "next_action")
        clean_ac = normalize_optional_text(acceptance_criteria, "acceptance_criteria")
        now = self._now_iso()
        item_id = self._new_id("proj")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            conn.execute(
                """
                INSERT INTO projects (
                    id, title, description, status, priority, responsibility_id,
                    acceptance_criteria, next_action, last_meaningful_progress_at,
                    last_stakeholder_update_at, due_date, created_at, updated_at, completed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    ProjectStatus.ACTIVE.value,
                    priority.value,
                    responsibility_id,
                    clean_ac,
                    clean_next,
                    None,
                    None,
                    clean_due,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(conn, "project", item_id, "create", actor, {"title": clean_title}, now)
        return self.get_project(item_id)

    def get_project(self, item_id: str) -> Project:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Project not found: {item_id!r}.")
            return self._row_to_project(row)

    def list_projects(self, *, status: ProjectStatus | None = None) -> list[Project]:
        query = "SELECT * FROM projects"
        params: tuple[str, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status.value,)
        query += " ORDER BY created_at ASC"
        with self._connect() as conn:
            return [self._row_to_project(r) for r in conn.execute(query, params).fetchall()]

    def update_project(
        self,
        item_id: str,
        *,
        status: ProjectStatus | None = None,
        next_action: str | None = None,
        record_progress_now: bool = False,
        record_stakeholder_update_now: bool = False,
        actor: str = "user",
    ) -> Project:
        existing = self.get_project(item_id)
        now = self._now_iso()
        target_status = status or existing.status
        validate_transition("project", existing.status, target_status)
        completed_at = now if target_status == ProjectStatus.COMPLETED else (
            None if target_status == ProjectStatus.ACTIVE else existing.completed_at
        )
        last_prog = now if record_progress_now else existing.last_meaningful_progress_at
        last_comm = now if record_stakeholder_update_now else existing.last_stakeholder_update_at
        new_next = (
            normalize_optional_text(next_action, "next_action") if next_action is not None else existing.next_action
        )
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE projects
                SET status = ?, next_action = ?, last_meaningful_progress_at = ?,
                    last_stakeholder_update_at = ?, updated_at = ?, completed_at = ?
                WHERE id = ?
                """,
                (target_status.value, new_next, last_prog, last_comm, now, completed_at, item_id),
            )
            self._record_audit(conn, "project", item_id, "update", actor, {"status": target_status.value}, now)
        return self.get_project(item_id)

    # --- Commitments ---

    def create_commitment(
        self,
        title: str,
        stakeholder: str,
        *,
        description: str = "",
        priority: Priority = Priority.MEDIUM,
        due_date: str | None = None,
        follow_up_date: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Commitment:
        clean_title = require_non_empty(title, "title")
        clean_stakeholder = require_non_empty(stakeholder, "stakeholder")
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_due = validate_iso_date(due_date, "due_date")
        clean_fu = validate_iso_date(follow_up_date, "follow_up_date")
        now = self._now_iso()
        item_id = self._new_id("comm")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            conn.execute(
                """
                INSERT INTO commitments (
                    id, title, description, stakeholder, status, priority, due_date, follow_up_date,
                    responsibility_id, project_id, created_at, updated_at, completed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    clean_stakeholder,
                    CommitmentStatus.OPEN.value,
                    priority.value,
                    clean_due,
                    clean_fu,
                    responsibility_id,
                    project_id,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(
                conn,
                "commitment",
                item_id,
                "create",
                actor,
                {"title": clean_title, "stakeholder": clean_stakeholder, "due_date": clean_due},
                now,
            )
        return self.get_commitment(item_id)

    def get_commitment(self, item_id: str) -> Commitment:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM commitments WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Commitment not found: {item_id!r}.")
            return self._row_to_commitment(row)

    def list_commitments(self, *, status: CommitmentStatus | None = None) -> list[Commitment]:
        query = "SELECT * FROM commitments"
        params: tuple[str, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status.value,)
        query += " ORDER BY COALESCE(due_date, '9999-12-31') ASC, created_at ASC"
        with self._connect() as conn:
            return [self._row_to_commitment(r) for r in conn.execute(query, params).fetchall()]

    def transition_commitment(
        self,
        item_id: str,
        target_status: CommitmentStatus,
        *,
        due_date: str | None = None,
        note: str | None = None,
        actor: str = "user",
    ) -> Commitment:
        existing = self.get_commitment(item_id)
        validate_transition("commitment", existing.status, target_status)
        now = self._now_iso()
        new_due = validate_iso_date(due_date, "due_date") if due_date is not None else existing.due_date
        completed_at = (
            now if target_status in (CommitmentStatus.FULFILLED, CommitmentStatus.CANCELLED) else None
        )
        new_desc = existing.description
        if note:
            clean_note = require_non_empty(note, "note")
            new_desc = f"{existing.description}\n{clean_note}".strip()
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE commitments
                SET status = ?, due_date = ?, description = ?, updated_at = ?, completed_at = ?
                WHERE id = ?
                """,
                (target_status.value, new_due, new_desc, now, completed_at, item_id),
            )
            self._record_audit(
                conn,
                "commitment",
                item_id,
                f"transition:{target_status.value}",
                actor,
                {"from": existing.status.value, "to": target_status.value, "due_date": new_due},
                now,
            )
        return self.get_commitment(item_id)

    # --- Waiting items ---

    def create_waiting_item(
        self,
        title: str,
        owner: str,
        *,
        follow_up_date: str | None = None,
        due_date: str | None = None,
        description: str = "",
        priority: Priority = Priority.MEDIUM,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> WaitingItem:
        clean_title = require_non_empty(title, "title")
        clean_owner = require_non_empty(owner, "owner")
        default_fu = (self.clock.now_utc().date() + timedelta(days=2)).isoformat()
        clean_fu = validate_iso_date(follow_up_date or default_fu, "follow_up_date", required=True)
        assert clean_fu is not None
        clean_due = validate_iso_date(due_date, "due_date")
        clean_desc = normalize_optional_text(description, "description") or ""
        now = self._now_iso()
        item_id = self._new_id("wait")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            conn.execute(
                """
                INSERT INTO waiting_items (
                    id, title, description, owner, status, priority, follow_up_date, due_date,
                    last_followed_up_at, responsibility_id, project_id, created_at, updated_at, resolved_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    clean_owner,
                    WaitingStatus.OPEN.value,
                    priority.value,
                    clean_fu,
                    clean_due,
                    None,
                    responsibility_id,
                    project_id,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(
                conn,
                "waiting_item",
                item_id,
                "create",
                actor,
                {"title": clean_title, "owner": clean_owner, "follow_up_date": clean_fu},
                now,
            )
        return self.get_waiting_item(item_id)

    def get_waiting_item(self, item_id: str) -> WaitingItem:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM waiting_items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Waiting item not found: {item_id!r}.")
            return self._row_to_waiting(row)

    def list_waiting_items(self, *, only_open: bool = False) -> list[WaitingItem]:
        query = "SELECT * FROM waiting_items"
        if only_open:
            query += " WHERE status IN ('open', 'followed_up')"
        query += " ORDER BY follow_up_date ASC, created_at ASC"
        with self._connect() as conn:
            return [self._row_to_waiting(r) for r in conn.execute(query).fetchall()]

    def record_waiting_followup(
        self,
        item_id: str,
        *,
        next_follow_up_date: str | None = None,
        actor: str = "user",
    ) -> WaitingItem:
        existing = self.get_waiting_item(item_id)
        validate_transition("waiting_item", existing.status, WaitingStatus.FOLLOWED_UP)
        now = self._now_iso()
        default_next = (self.clock.now_utc().date() + timedelta(days=2)).isoformat()
        clean_fu = validate_iso_date(next_follow_up_date or default_next, "follow_up_date", required=True)
        assert clean_fu is not None
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE waiting_items
                SET status = ?, follow_up_date = ?, last_followed_up_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (WaitingStatus.FOLLOWED_UP.value, clean_fu, now, now, item_id),
            )
            self._record_audit(
                conn, "waiting_item", item_id, "follow_up", actor, {"next_follow_up_date": clean_fu}, now
            )
        return self.get_waiting_item(item_id)

    def transition_waiting_item(
        self,
        item_id: str,
        target_status: WaitingStatus,
        *,
        actor: str = "user",
    ) -> WaitingItem:
        existing = self.get_waiting_item(item_id)
        validate_transition("waiting_item", existing.status, target_status)
        now = self._now_iso()
        resolved_at = now if target_status in (WaitingStatus.RESOLVED, WaitingStatus.CANCELLED) else None
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE waiting_items SET status = ?, updated_at = ?, resolved_at = ? WHERE id = ?",
                (target_status.value, now, resolved_at, item_id),
            )
            self._record_audit(
                conn,
                "waiting_item",
                item_id,
                f"transition:{target_status.value}",
                actor,
                {"from": existing.status.value, "to": target_status.value},
                now,
            )
        return self.get_waiting_item(item_id)

    # --- Objectives ---

    def create_objective(
        self,
        title: str,
        target_date: str,
        *,
        rank: ObjectiveRank = ObjectiveRank.PRIMARY,
        description: str = "",
        first_action: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        carried_from_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Objective:
        clean_title = require_non_empty(title, "title")
        clean_date = validate_iso_date(target_date, "target_date", required=True)
        assert clean_date is not None
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_first = normalize_optional_text(first_action, "first_action")
        now = self._now_iso()
        item_id = self._new_id("obj")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            self._ensure_fk_exists(conn, "objectives", carried_from_id, "carried_from_objective")
            conn.execute(
                """
                INSERT INTO objectives (
                    id, title, description, target_date, rank, status, responsibility_id,
                    project_id, carried_from_id, first_action, created_at, updated_at, completed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    clean_date,
                    rank.value,
                    ObjectiveStatus.PLANNED.value,
                    responsibility_id,
                    project_id,
                    carried_from_id,
                    clean_first,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(
                conn,
                "objective",
                item_id,
                "create",
                actor,
                {"title": clean_title, "target_date": clean_date, "rank": rank.value},
                now,
            )
        return self.get_objective(item_id)

    def get_objective(self, item_id: str) -> Objective:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM objectives WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Objective not found: {item_id!r}.")
            return self._row_to_objective(row)

    def list_objectives(
        self,
        *,
        target_date: str | None = None,
        status: ObjectiveStatus | None = None,
    ) -> list[Objective]:
        clauses: list[str] = []
        params: list[str] = []
        if target_date is not None:
            clauses.append("target_date = ?")
            params.append(target_date)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        query = (
            f"SELECT * FROM objectives{where} "
            "ORDER BY target_date DESC, CASE rank WHEN 'primary' THEN 0 ELSE 1 END, created_at ASC"
        )
        with self._connect() as conn:
            return [self._row_to_objective(r) for r in conn.execute(query, params).fetchall()]

    def transition_objective(
        self,
        item_id: str,
        target_status: ObjectiveStatus,
        *,
        actor: str = "user",
    ) -> Objective:
        existing = self.get_objective(item_id)
        validate_transition("objective", existing.status, target_status)
        now = self._now_iso()
        completed_at = now if target_status == ObjectiveStatus.COMPLETED else None
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE objectives SET status = ?, updated_at = ?, completed_at = ? WHERE id = ?",
                (target_status.value, now, completed_at, item_id),
            )
            self._record_audit(
                conn,
                "objective",
                item_id,
                f"transition:{target_status.value}",
                actor,
                {"from": existing.status.value, "to": target_status.value},
                now,
            )
        return self.get_objective(item_id)

    def carry_forward_objective(
        self,
        objective_id: str,
        new_target_date: str,
        *,
        new_rank: ObjectiveRank | None = None,
        actor: str = "user",
    ) -> Objective:
        existing = self.get_objective(objective_id)
        validate_transition("objective", existing.status, ObjectiveStatus.CARRIED_FORWARD)
        clean_date = validate_iso_date(new_target_date, "new_target_date", required=True)
        assert clean_date is not None
        now = self._now_iso()
        new_id = self._new_id("obj")
        rank = new_rank or existing.rank
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE objectives SET status = ?, updated_at = ? WHERE id = ?",
                (ObjectiveStatus.CARRIED_FORWARD.value, now, objective_id),
            )
            conn.execute(
                """
                INSERT INTO objectives (
                    id, title, description, target_date, rank, status, responsibility_id,
                    project_id, carried_from_id, first_action, created_at, updated_at, completed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    existing.title,
                    existing.description,
                    clean_date,
                    rank.value,
                    ObjectiveStatus.PLANNED.value,
                    existing.responsibility_id,
                    existing.project_id,
                    objective_id,
                    existing.first_action,
                    now,
                    now,
                    None,
                    existing.provenance.value,
                ),
            )
            self._record_audit(
                conn,
                "objective",
                objective_id,
                "carry_forward",
                actor,
                {"new_objective_id": new_id, "new_target_date": clean_date},
                now,
            )
        return self.get_objective(new_id)

    # --- Actions ---

    def create_action(
        self,
        title: str,
        *,
        priority: Priority = Priority.MEDIUM,
        due_date: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        objective_id: str | None = None,
        risk_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Action:
        clean_title = require_non_empty(title, "title")
        clean_due = validate_iso_date(due_date, "due_date")
        now = self._now_iso()
        item_id = self._new_id("act")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            self._ensure_fk_exists(conn, "objectives", objective_id, "objective")
            self._ensure_fk_exists(conn, "risks", risk_id, "risk")
            conn.execute(
                """
                INSERT INTO actions (
                    id, title, status, priority, due_date, responsibility_id, project_id,
                    objective_id, risk_id, created_at, updated_at, completed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    ActionStatus.PENDING.value,
                    priority.value,
                    clean_due,
                    responsibility_id,
                    project_id,
                    objective_id,
                    risk_id,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(conn, "action", item_id, "create", actor, {"title": clean_title}, now)
        return self.get_action(item_id)

    def get_action(self, item_id: str) -> Action:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM actions WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Action not found: {item_id!r}.")
            return self._row_to_action(row)

    def transition_action(self, item_id: str, target_status: ActionStatus, *, actor: str = "user") -> Action:
        existing = self.get_action(item_id)
        validate_transition("action", existing.status, target_status)
        now = self._now_iso()
        completed_at = now if target_status == ActionStatus.DONE else None
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE actions SET status = ?, updated_at = ?, completed_at = ? WHERE id = ?",
                (target_status.value, now, completed_at, item_id),
            )
            self._record_audit(
                conn, "action", item_id, f"transition:{target_status.value}", actor, {}, now
            )
        return self.get_action(item_id)

    # --- Blockers ---

    def create_blocker(
        self,
        title: str,
        *,
        description: str = "",
        priority: Priority = Priority.HIGH,
        owner_or_escalation: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        objective_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Blocker:
        clean_title = require_non_empty(title, "title")
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_owner = normalize_optional_text(owner_or_escalation, "owner_or_escalation")
        now = self._now_iso()
        item_id = self._new_id("blk")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            self._ensure_fk_exists(conn, "objectives", objective_id, "objective")
            conn.execute(
                """
                INSERT INTO blockers (
                    id, title, description, status, priority, owner_or_escalation,
                    responsibility_id, project_id, objective_id, created_at, updated_at, resolved_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    BlockerStatus.OPEN.value,
                    priority.value,
                    clean_owner,
                    responsibility_id,
                    project_id,
                    objective_id,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(conn, "blocker", item_id, "create", actor, {"title": clean_title}, now)
        return self.get_blocker(item_id)

    def get_blocker(self, item_id: str) -> Blocker:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM blockers WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Blocker not found: {item_id!r}.")
            return self._row_to_blocker(row)

    def list_blockers(self, *, only_open: bool = False) -> list[Blocker]:
        query = "SELECT * FROM blockers"
        if only_open:
            query += " WHERE status IN ('open', 'escalated')"
        query += " ORDER BY created_at ASC"
        with self._connect() as conn:
            return [self._row_to_blocker(r) for r in conn.execute(query).fetchall()]

    def transition_blocker(
        self,
        item_id: str,
        target_status: BlockerStatus,
        *,
        owner_or_escalation: str | None = None,
        actor: str = "user",
    ) -> Blocker:
        existing = self.get_blocker(item_id)
        validate_transition("blocker", existing.status, target_status)
        now = self._now_iso()
        resolved_at = now if target_status == BlockerStatus.RESOLVED else None
        new_owner = (
            normalize_optional_text(owner_or_escalation, "owner_or_escalation")
            if owner_or_escalation is not None
            else existing.owner_or_escalation
        )
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE blockers SET status = ?, owner_or_escalation = ?, updated_at = ?, resolved_at = ? WHERE id = ?",
                (target_status.value, new_owner, now, resolved_at, item_id),
            )
            self._record_audit(
                conn,
                "blocker",
                item_id,
                f"transition:{target_status.value}",
                actor,
                {"from": existing.status.value, "to": target_status.value},
                now,
            )
        return self.get_blocker(item_id)

    # --- Risks ---

    def create_risk(
        self,
        title: str,
        *,
        description: str = "",
        priority: Priority = Priority.MEDIUM,
        mitigation_action: str | None = None,
        follow_up_date: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Risk:
        clean_title = require_non_empty(title, "title")
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_mit = normalize_optional_text(mitigation_action, "mitigation_action")
        clean_fu = validate_iso_date(follow_up_date, "follow_up_date")
        now = self._now_iso()
        item_id = self._new_id("risk")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            conn.execute(
                """
                INSERT INTO risks (
                    id, title, description, status, priority, mitigation_action, follow_up_date,
                    responsibility_id, project_id, created_at, updated_at, closed_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    RiskStatus.OPEN.value,
                    priority.value,
                    clean_mit,
                    clean_fu,
                    responsibility_id,
                    project_id,
                    now,
                    now,
                    None,
                    provenance.value,
                ),
            )
            self._record_audit(conn, "risk", item_id, "create", actor, {"title": clean_title}, now)
        return self.get_risk(item_id)

    def get_risk(self, item_id: str) -> Risk:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM risks WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Risk not found: {item_id!r}.")
            return self._row_to_risk(row)

    def list_risks(self, *, only_open: bool = False) -> list[Risk]:
        query = "SELECT * FROM risks"
        if only_open:
            query += " WHERE status IN ('open', 'mitigating')"
        query += " ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, created_at ASC"
        with self._connect() as conn:
            return [self._row_to_risk(r) for r in conn.execute(query).fetchall()]

    def update_risk(
        self,
        item_id: str,
        *,
        status: RiskStatus | None = None,
        mitigation_action: str | None = None,
        follow_up_date: str | None = None,
        actor: str = "user",
    ) -> Risk:
        existing = self.get_risk(item_id)
        target_status = status or existing.status
        validate_transition("risk", existing.status, target_status)
        now = self._now_iso()
        closed_at = now if target_status == RiskStatus.CLOSED else None
        new_mit = (
            normalize_optional_text(mitigation_action, "mitigation_action")
            if mitigation_action is not None
            else existing.mitigation_action
        )
        new_fu = validate_iso_date(follow_up_date, "follow_up_date") if follow_up_date is not None else existing.follow_up_date
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE risks
                SET status = ?, mitigation_action = ?, follow_up_date = ?, updated_at = ?, closed_at = ?
                WHERE id = ?
                """,
                (target_status.value, new_mit, new_fu, now, closed_at, item_id),
            )
            self._record_audit(
                conn, "risk", item_id, "update", actor, {"status": target_status.value}, now
            )
        return self.get_risk(item_id)

    # --- Decisions ---

    def create_decision(
        self,
        title: str,
        *,
        description: str = "",
        status: DecisionStatus = DecisionStatus.PENDING,
        stakeholders: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Decision:
        clean_title = require_non_empty(title, "title")
        clean_desc = normalize_optional_text(description, "description") or ""
        clean_stakeholders = normalize_optional_text(stakeholders, "stakeholders")
        now = self._now_iso()
        item_id = self._new_id("dec")
        decided_at = now if status == DecisionStatus.AGREED else None
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            conn.execute(
                """
                INSERT INTO decisions (
                    id, title, description, status, stakeholders, decided_at,
                    responsibility_id, project_id, created_at, updated_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_title,
                    clean_desc,
                    status.value,
                    clean_stakeholders,
                    decided_at,
                    responsibility_id,
                    project_id,
                    now,
                    now,
                    provenance.value,
                ),
            )
            self._record_audit(conn, "decision", item_id, "create", actor, {"title": clean_title}, now)
        return self.get_decision(item_id)

    def get_decision(self, item_id: str) -> Decision:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM decisions WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Decision not found: {item_id!r}.")
            return self._row_to_decision(row)

    # --- Activities ---

    def record_activity(
        self,
        summary: str,
        *,
        kind: ActivityKind = ActivityKind.PROGRESS,
        occurred_at: str | None = None,
        responsibility_id: str | None = None,
        project_id: str | None = None,
        objective_id: str | None = None,
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Activity:
        clean_summary = require_non_empty(summary, "summary", max_length=1000)
        now = self._now_iso()
        occ = validate_iso_datetime(occurred_at or now, "occurred_at")
        item_id = self._new_id("ev")
        with self._connect() as conn, conn:
            self._ensure_fk_exists(conn, "responsibilities", responsibility_id, "responsibility")
            self._ensure_fk_exists(conn, "projects", project_id, "project")
            self._ensure_fk_exists(conn, "objectives", objective_id, "objective")
            conn.execute(
                """
                INSERT INTO activities (
                    id, summary, kind, occurred_at, responsibility_id, project_id, objective_id, created_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    clean_summary,
                    kind.value,
                    occ,
                    responsibility_id,
                    project_id,
                    objective_id,
                    now,
                    provenance.value,
                ),
            )
            if kind == ActivityKind.PROGRESS:
                if responsibility_id:
                    conn.execute(
                        "UPDATE responsibilities SET last_meaningful_progress_at = ?, updated_at = ? WHERE id = ?",
                        (occ, now, responsibility_id),
                    )
                if project_id:
                    conn.execute(
                        "UPDATE projects SET last_meaningful_progress_at = ?, updated_at = ? WHERE id = ?",
                        (occ, now, project_id),
                    )
            self._record_audit(
                conn, "activity", item_id, "create", actor, {"kind": kind.value, "summary": clean_summary}, now
            )
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM activities WHERE id = ?", (item_id,)).fetchone()
            assert row is not None
            return self._row_to_activity(row)

    def list_activities(self, *, limit: int = 20) -> list[Activity]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM activities ORDER BY occurred_at DESC, created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_activity(r) for r in rows]

    # --- Reflections ---

    def create_reflection(
        self,
        period: ReflectionPeriod,
        period_start: str,
        period_end: str,
        observations: str,
        *,
        adjustments: tuple[str, ...] = (),
        provenance: Provenance = Provenance.USER_CONFIRMED,
        actor: str = "user",
    ) -> Reflection:
        clean_start = validate_iso_date(period_start, "period_start", required=True)
        clean_end = validate_iso_date(period_end, "period_end", required=True)
        assert clean_start is not None and clean_end is not None
        clean_obs = require_non_empty(observations, "observations", max_length=4000)
        clean_adj = validate_reflection_adjustments(adjustments)
        now = self._now_iso()
        item_id = self._new_id("ref")
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO reflections (
                    id, period, period_start, period_end, observations, adjustments_json, created_at, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    period.value,
                    clean_start,
                    clean_end,
                    clean_obs,
                    json.dumps(list(clean_adj)),
                    now,
                    provenance.value,
                ),
            )
            self._record_audit(conn, "reflection", item_id, "create", actor, {"period": period.value}, now)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM reflections WHERE id = ?", (item_id,)).fetchone()
            assert row is not None
            return self._row_to_reflection(row)

    # --- Workflow runs ---

    def get_workflow_run(self, workflow: str, checkpoint: str, scheduled_date: str) -> WorkflowRun | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workflow_runs WHERE workflow = ? AND checkpoint = ? AND scheduled_date = ?",
                (workflow, checkpoint, scheduled_date),
            ).fetchone()
            return self._row_to_workflow_run(row) if row else None

    def get_workflow_run_by_id(self, run_id: str) -> WorkflowRun:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise DomainValidationError(f"Workflow run not found: {run_id!r}.")
            return self._row_to_workflow_run(row)

    def get_or_create_workflow_run(
        self,
        workflow: str,
        checkpoint: str,
        scheduled_date: str,
        scheduled_for: str,
        *,
        initial_status: WorkflowRunStatus = WorkflowRunStatus.SCHEDULED,
        actor: str = "system",
    ) -> tuple[WorkflowRun, bool]:
        """Atomically fetch or create a workflow run for `(workflow, checkpoint, scheduled_date)`."""
        clean_date = validate_iso_date(scheduled_date, "scheduled_date", required=True)
        assert clean_date is not None
        clean_for = validate_iso_datetime(scheduled_for, "scheduled_for")
        now = self._now_iso()
        new_id = self._new_id("run")
        started_at = now if initial_status == WorkflowRunStatus.IN_PROGRESS else None
        with self._connect() as conn, conn:
            existing = conn.execute(
                "SELECT * FROM workflow_runs WHERE workflow = ? AND checkpoint = ? AND scheduled_date = ?",
                (workflow, checkpoint, clean_date),
            ).fetchone()
            if existing is not None:
                return self._row_to_workflow_run(existing), False
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    id, workflow, checkpoint, scheduled_date, scheduled_for, status,
                    reminder_count, snooze_until, started_at, completed_at, artifact_path, notes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    workflow,
                    checkpoint,
                    clean_date,
                    clean_for,
                    initial_status.value,
                    0,
                    None,
                    started_at,
                    None,
                    None,
                    None,
                    now,
                    now,
                ),
            )
            self._record_audit(
                conn,
                "workflow_run",
                new_id,
                "create",
                actor,
                {"workflow": workflow, "checkpoint": checkpoint, "scheduled_date": clean_date},
                now,
            )
        return self.get_workflow_run_by_id(new_id), True

    def update_workflow_run(
        self,
        run_id: str,
        *,
        status: WorkflowRunStatus,
        increment_reminder: bool = False,
        snooze_until: str | None = None,
        clear_snooze: bool = False,
        artifact_path: str | None = None,
        notes: str | None = None,
        actor: str = "system",
    ) -> WorkflowRun:
        existing = self.get_workflow_run_by_id(run_id)
        validate_transition("workflow_run", existing.status, status)
        now = self._now_iso()
        reminder_count = existing.reminder_count + (1 if increment_reminder else 0)
        new_snooze = None if clear_snooze else (
            validate_iso_datetime(snooze_until, "snooze_until") if snooze_until is not None else existing.snooze_until
        )
        started_at = existing.started_at
        if status == WorkflowRunStatus.IN_PROGRESS and started_at is None:
            started_at = now
        completed_at = existing.completed_at
        if status == WorkflowRunStatus.COMPLETED:
            if started_at is None:
                started_at = now
            completed_at = now
        new_artifact = artifact_path if artifact_path is not None else existing.artifact_path
        new_notes = notes if notes is not None else existing.notes

        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE workflow_runs
                SET status = ?, reminder_count = ?, snooze_until = ?, started_at = ?,
                    completed_at = ?, artifact_path = ?, notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status.value,
                    reminder_count,
                    new_snooze,
                    started_at,
                    completed_at,
                    new_artifact,
                    new_notes,
                    now,
                    run_id,
                ),
            )
            self._record_audit(
                conn,
                "workflow_run",
                run_id,
                f"transition:{status.value}",
                actor,
                {"from": existing.status.value, "to": status.value, "reminder_count": reminder_count},
                now,
            )
        return self.get_workflow_run_by_id(run_id)

    def list_workflow_runs(
        self, *, scheduled_date: str | None = None, limit: int = 20
    ) -> list[WorkflowRun]:
        query = "SELECT * FROM workflow_runs"
        params: list[Any] = []
        if scheduled_date is not None:
            query += " WHERE scheduled_date = ?"
            params.append(scheduled_date)
        query += " ORDER BY scheduled_date DESC, scheduled_for DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [self._row_to_workflow_run(r) for r in conn.execute(query, params).fetchall()]

    # --- Deterministic snapshots & indicators ---

    def daily_snapshot(self, local_date: date, stale_days: int = 7) -> DailySnapshot:
        date_str = local_date.isoformat()
        stale_cutoff = (self.clock.now_utc() - timedelta(days=stale_days)).isoformat()

        active_resps = self.list_responsibilities(status=ResponsibilityStatus.ACTIVE)
        stale_resps = [
            r
            for r in active_resps
            if (r.last_meaningful_progress_at or r.created_at) <= stale_cutoff
        ]
        active_projects = [
            p for p in self.list_projects() if p.status in (ProjectStatus.ACTIVE, ProjectStatus.BLOCKED)
        ]

        today_objectives = self.list_objectives(target_date=date_str)
        with self._connect() as conn:
            prev_rows = conn.execute(
                """
                SELECT * FROM objectives
                WHERE target_date < ? AND status IN ('planned', 'in_progress')
                ORDER BY target_date DESC, created_at ASC
                """,
                (date_str,),
            ).fetchall()
        prev_unfinished = [self._row_to_objective(r) for r in prev_rows]

        open_commitments = [
            c
            for c in self.list_commitments()
            if c.status in (CommitmentStatus.OPEN, CommitmentStatus.RENEGOTIATED)
        ]
        overdue_comm = [c for c in open_commitments if c.due_date is not None and c.due_date < date_str]
        due_today_comm = [c for c in open_commitments if c.due_date == date_str]
        upcoming_comm = [c for c in open_commitments if c.due_date is None or c.due_date > date_str]

        open_waiting = self.list_waiting_items(only_open=True)
        needing_followup = [w for w in open_waiting if w.follow_up_date <= date_str]

        return DailySnapshot(
            local_date=date_str,
            active_responsibilities=tuple(active_resps),
            stale_responsibilities=tuple(stale_resps),
            active_projects=tuple(active_projects),
            today_objectives=tuple(today_objectives),
            unfinished_previous_objectives=tuple(prev_unfinished),
            overdue_commitments=tuple(overdue_comm),
            due_today_commitments=tuple(due_today_comm),
            upcoming_commitments=tuple(upcoming_comm),
            waiting_needing_followup=tuple(needing_followup),
            all_open_waiting=tuple(open_waiting),
            open_blockers=tuple(self.list_blockers(only_open=True)),
            open_risks=tuple(self.list_risks(only_open=True)),
            recent_activities=tuple(self.list_activities(limit=10)),
        )

    def behavioral_indicators(self, since_date: date, until_date: date) -> BehavioralIndicators:
        since_str = since_date.isoformat()
        until_str = until_date.isoformat()
        with self._connect() as conn:
            runs = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM workflow_runs WHERE scheduled_date BETWEEN ? AND ? GROUP BY status",
                (since_str, until_str),
            ).fetchall()
            run_counts = {r["status"]: int(r["cnt"]) for r in runs}

            fulfilled_comm = conn.execute(
                """
                SELECT COUNT(*) FROM commitments
                WHERE status = 'fulfilled' AND substr(completed_at, 1, 10) BETWEEN ? AND ?
                """,
                (since_str, until_str),
            ).fetchone()[0]
            open_comm = conn.execute(
                "SELECT COUNT(*) FROM commitments WHERE status IN ('open', 'renegotiated')"
            ).fetchone()[0]
            overdue_comm = conn.execute(
                """
                SELECT COUNT(*) FROM commitments
                WHERE status IN ('open', 'renegotiated') AND due_date IS NOT NULL AND due_date < ?
                """,
                (until_str,),
            ).fetchone()[0]

            obj_completed = conn.execute(
                "SELECT COUNT(*) FROM objectives WHERE target_date BETWEEN ? AND ? AND status = 'completed'",
                (since_str, until_str),
            ).fetchone()[0]
            obj_carried = conn.execute(
                "SELECT COUNT(*) FROM objectives WHERE target_date BETWEEN ? AND ? AND status = 'carried_forward'",
                (since_str, until_str),
            ).fetchone()[0]

        active_resps = self.list_responsibilities(status=ResponsibilityStatus.ACTIVE)
        with_next = sum(1 for r in active_resps if r.next_action)

        return BehavioralIndicators(
            since_date=since_str,
            until_date=until_str,
            checkpoints_completed=run_counts.get(WorkflowRunStatus.COMPLETED.value, 0),
            checkpoints_skipped=run_counts.get(WorkflowRunStatus.SKIPPED.value, 0),
            checkpoints_missed=run_counts.get(WorkflowRunStatus.MISSED.value, 0),
            commitments_fulfilled=int(fulfilled_comm),
            commitments_open=int(open_comm),
            commitments_overdue=int(overdue_comm),
            objectives_completed=int(obj_completed),
            objectives_carried_forward=int(obj_carried),
            responsibilities_active=len(active_resps),
            responsibilities_with_next_action=with_next,
        )

    def list_audit_entries(self, *, limit: int = 50) -> list[AuditEntry]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [
                AuditEntry(
                    id=int(r["id"]),
                    entity_type=r["entity_type"],
                    entity_id=r["entity_id"],
                    action=r["action"],
                    actor=r["actor"],
                    details_json=r["details_json"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def export_data(self) -> dict[str, Any]:
        """Export the entire workspace database as a structured JSON-serializable dictionary."""
        tables = (
            "responsibilities",
            "projects",
            "commitments",
            "waiting_items",
            "objectives",
            "actions",
            "blockers",
            "risks",
            "decisions",
            "activities",
            "reflections",
            "workflow_runs",
            "audit_log",
        )
        payload: dict[str, Any] = {
            "schema_version": self.schema_version(),
            "exported_at": self._now_iso(),
            "tables": {},
        }
        with self._connect() as conn:
            for table in tables:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                payload["tables"][table] = [dict(r) for r in rows]
        return payload

    def backup_to(self, destination: Path) -> Path:
        """Create a consistent online SQLite backup at `destination` with 0o600 permissions."""
        ensure_private_dir(destination.parent)
        with self._connect() as src:
            dst = sqlite3.connect(destination)
            try:
                src.backup(dst)
            finally:
                dst.close()
        destination.chmod(0o600)
        return destination


def serialize_dataclass(obj: Any) -> dict[str, Any]:
    """Convert a domain dataclass (with StrEnum values) into JSON-friendly primitives."""
    raw = asdict(obj)
    return {
        k: (v.value if hasattr(v, "value") else list(v) if isinstance(v, tuple) else v)
        for k, v in raw.items()
    }
