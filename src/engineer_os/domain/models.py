"""Explicit domain entities and enums for professional accountability."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Priority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Provenance(StrEnum):
    USER_CONFIRMED = "user_confirmed"
    USER_CAPTURED = "user_captured"
    AI_SUGGESTED_CONFIRMED = "ai_suggested_confirmed"
    SYSTEM_RECORDED = "system_recorded"


class ResponsibilityStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class CommitmentStatus(StrEnum):
    OPEN = "open"
    FULFILLED = "fulfilled"
    RENEGOTIATED = "renegotiated"
    CANCELLED = "cancelled"


class WaitingStatus(StrEnum):
    OPEN = "open"
    FOLLOWED_UP = "followed_up"
    RESOLVED = "resolved"
    CANCELLED = "cancelled"


class ObjectiveRank(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"


class ObjectiveStatus(StrEnum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CARRIED_FORWARD = "carried_forward"
    DROPPED = "dropped"


class ActionStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    DROPPED = "dropped"


class BlockerStatus(StrEnum):
    OPEN = "open"
    ESCALATED = "escalated"
    RESOLVED = "resolved"


class RiskStatus(StrEnum):
    OPEN = "open"
    MITIGATING = "mitigating"
    MITIGATED = "mitigated"
    REALIZED = "realized"
    CLOSED = "closed"


class DecisionStatus(StrEnum):
    PENDING = "pending"
    AGREED = "agreed"
    SUPERSEDED = "superseded"
    DEFERRED = "deferred"


class ActivityKind(StrEnum):
    PROGRESS = "progress"
    INTERRUPTION = "interruption"
    COMMUNICATION = "communication"
    NOTE = "note"


class ReflectionPeriod(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"


class WorkflowRunStatus(StrEnum):
    SCHEDULED = "scheduled"
    NOTIFIED = "notified"
    SNOOZED = "snoozed"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    MISSED = "missed"


@dataclass(frozen=True)
class Responsibility:
    """An ongoing area of ownership that persists across days."""

    id: str
    title: str
    description: str
    status: ResponsibilityStatus
    priority: Priority
    next_action: str | None
    last_meaningful_progress_at: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Project:
    """A bounded engineering initiative with an intended outcome."""

    id: str
    title: str
    description: str
    status: ProjectStatus
    priority: Priority
    responsibility_id: str | None
    acceptance_criteria: str | None
    next_action: str | None
    last_meaningful_progress_at: str | None
    last_stakeholder_update_at: str | None
    due_date: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Commitment:
    """An explicit promise made to another person."""

    id: str
    title: str
    description: str
    stakeholder: str
    status: CommitmentStatus
    priority: Priority
    due_date: str | None
    follow_up_date: str | None
    responsibility_id: str | None
    project_id: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class WaitingItem:
    """An unresolved external dependency requiring follow-up."""

    id: str
    title: str
    description: str
    owner: str
    status: WaitingStatus
    priority: Priority
    follow_up_date: str
    due_date: str | None
    last_followed_up_at: str | None
    responsibility_id: str | None
    project_id: str | None
    created_at: str
    updated_at: str
    resolved_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Objective:
    """A concrete outcome the user intends to achieve on a target date."""

    id: str
    title: str
    description: str
    target_date: str
    rank: ObjectiveRank
    status: ObjectiveStatus
    responsibility_id: str | None
    project_id: str | None
    carried_from_id: str | None
    first_action: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Action:
    """A specific actionable next step."""

    id: str
    title: str
    status: ActionStatus
    priority: Priority
    due_date: str | None
    responsibility_id: str | None
    project_id: str | None
    objective_id: str | None
    risk_id: str | None
    created_at: str
    updated_at: str
    completed_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Blocker:
    """A condition currently preventing progress."""

    id: str
    title: str
    description: str
    status: BlockerStatus
    priority: Priority
    owner_or_escalation: str | None
    responsibility_id: str | None
    project_id: str | None
    objective_id: str | None
    created_at: str
    updated_at: str
    resolved_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Risk:
    """A potential future problem with optional mitigation tracking."""

    id: str
    title: str
    description: str
    status: RiskStatus
    priority: Priority
    mitigation_action: str | None
    follow_up_date: str | None
    responsibility_id: str | None
    project_id: str | None
    created_at: str
    updated_at: str
    closed_at: str | None
    provenance: Provenance


@dataclass(frozen=True)
class Decision:
    """An agreed or pending technical/organizational decision."""

    id: str
    title: str
    description: str
    status: DecisionStatus
    stakeholders: str | None
    decided_at: str | None
    responsibility_id: str | None
    project_id: str | None
    created_at: str
    updated_at: str
    provenance: Provenance


@dataclass(frozen=True)
class Activity:
    """Confirmed work, interruption, or communication that has actually occurred."""

    id: str
    summary: str
    kind: ActivityKind
    occurred_at: str
    responsibility_id: str | None
    project_id: str | None
    objective_id: str | None
    created_at: str
    provenance: Provenance


@dataclass(frozen=True)
class Reflection:
    """A user's observation about working habits and practical adjustments."""

    id: str
    period: ReflectionPeriod
    period_start: str
    period_end: str
    observations: str
    adjustments: tuple[str, ...]
    created_at: str
    provenance: Provenance


@dataclass(frozen=True)
class WorkflowRun:
    """Identifiable execution record of a workflow checkpoint."""

    id: str
    workflow: str
    checkpoint: str
    scheduled_date: str
    scheduled_for: str
    status: WorkflowRunStatus
    reminder_count: int
    snooze_until: str | None
    started_at: str | None
    completed_at: str | None
    artifact_path: str | None
    notes: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class AuditEntry:
    """Immutable audit trail entry for a domain or workflow state mutation."""

    id: int
    entity_type: str
    entity_id: str
    action: str
    actor: str
    details_json: str
    created_at: str
