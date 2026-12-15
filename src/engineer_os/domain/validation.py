"""Domain validation and explicit state-transition rules."""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum

from engineer_os.domain.models import (
    ActionStatus,
    BlockerStatus,
    CommitmentStatus,
    DecisionStatus,
    ObjectiveStatus,
    ProjectStatus,
    ResponsibilityStatus,
    RiskStatus,
    WaitingStatus,
    WorkflowRunStatus,
)


class DomainValidationError(ValueError):
    """Raised when domain input or a state transition violates business rules."""


TRANSITIONS: dict[str, dict[StrEnum, frozenset[StrEnum]]] = {
    "responsibility": {
        ResponsibilityStatus.ACTIVE: frozenset(
            {ResponsibilityStatus.PAUSED, ResponsibilityStatus.COMPLETED, ResponsibilityStatus.ARCHIVED}
        ),
        ResponsibilityStatus.PAUSED: frozenset(
            {ResponsibilityStatus.ACTIVE, ResponsibilityStatus.COMPLETED, ResponsibilityStatus.ARCHIVED}
        ),
        ResponsibilityStatus.COMPLETED: frozenset({ResponsibilityStatus.ARCHIVED, ResponsibilityStatus.ACTIVE}),
        ResponsibilityStatus.ARCHIVED: frozenset(),
    },
    "project": {
        ProjectStatus.ACTIVE: frozenset({ProjectStatus.BLOCKED, ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED}),
        ProjectStatus.BLOCKED: frozenset({ProjectStatus.ACTIVE, ProjectStatus.COMPLETED, ProjectStatus.ARCHIVED}),
        ProjectStatus.COMPLETED: frozenset({ProjectStatus.ARCHIVED, ProjectStatus.ACTIVE}),
        ProjectStatus.ARCHIVED: frozenset(),
    },
    "commitment": {
        CommitmentStatus.OPEN: frozenset(
            {CommitmentStatus.FULFILLED, CommitmentStatus.RENEGOTIATED, CommitmentStatus.CANCELLED}
        ),
        CommitmentStatus.RENEGOTIATED: frozenset(
            {CommitmentStatus.OPEN, CommitmentStatus.FULFILLED, CommitmentStatus.CANCELLED}
        ),
        CommitmentStatus.FULFILLED: frozenset(),
        CommitmentStatus.CANCELLED: frozenset(),
    },
    "waiting_item": {
        WaitingStatus.OPEN: frozenset(
            {WaitingStatus.FOLLOWED_UP, WaitingStatus.RESOLVED, WaitingStatus.CANCELLED}
        ),
        WaitingStatus.FOLLOWED_UP: frozenset(
            {WaitingStatus.OPEN, WaitingStatus.FOLLOWED_UP, WaitingStatus.RESOLVED, WaitingStatus.CANCELLED}
        ),
        WaitingStatus.RESOLVED: frozenset(),
        WaitingStatus.CANCELLED: frozenset(),
    },
    "objective": {
        ObjectiveStatus.PLANNED: frozenset(
            {
                ObjectiveStatus.IN_PROGRESS,
                ObjectiveStatus.COMPLETED,
                ObjectiveStatus.CARRIED_FORWARD,
                ObjectiveStatus.DROPPED,
            }
        ),
        ObjectiveStatus.IN_PROGRESS: frozenset(
            {ObjectiveStatus.COMPLETED, ObjectiveStatus.CARRIED_FORWARD, ObjectiveStatus.DROPPED}
        ),
        ObjectiveStatus.COMPLETED: frozenset(),
        ObjectiveStatus.CARRIED_FORWARD: frozenset(),
        ObjectiveStatus.DROPPED: frozenset(),
    },
    "action": {
        ActionStatus.PENDING: frozenset({ActionStatus.DONE, ActionStatus.DROPPED}),
        ActionStatus.DONE: frozenset(),
        ActionStatus.DROPPED: frozenset(),
    },
    "blocker": {
        BlockerStatus.OPEN: frozenset({BlockerStatus.ESCALATED, BlockerStatus.RESOLVED}),
        BlockerStatus.ESCALATED: frozenset({BlockerStatus.OPEN, BlockerStatus.RESOLVED}),
        BlockerStatus.RESOLVED: frozenset(),
    },
    "risk": {
        RiskStatus.OPEN: frozenset(
            {RiskStatus.MITIGATING, RiskStatus.MITIGATED, RiskStatus.REALIZED, RiskStatus.CLOSED}
        ),
        RiskStatus.MITIGATING: frozenset({RiskStatus.MITIGATED, RiskStatus.REALIZED, RiskStatus.CLOSED}),
        RiskStatus.MITIGATED: frozenset({RiskStatus.OPEN, RiskStatus.CLOSED}),
        RiskStatus.REALIZED: frozenset({RiskStatus.CLOSED}),
        RiskStatus.CLOSED: frozenset(),
    },
    "decision": {
        DecisionStatus.PENDING: frozenset({DecisionStatus.AGREED, DecisionStatus.DEFERRED}),
        DecisionStatus.DEFERRED: frozenset({DecisionStatus.PENDING, DecisionStatus.AGREED}),
        DecisionStatus.AGREED: frozenset({DecisionStatus.SUPERSEDED}),
        DecisionStatus.SUPERSEDED: frozenset(),
    },
    "workflow_run": {
        WorkflowRunStatus.SCHEDULED: frozenset(
            {
                WorkflowRunStatus.NOTIFIED,
                WorkflowRunStatus.SNOOZED,
                WorkflowRunStatus.IN_PROGRESS,
                WorkflowRunStatus.COMPLETED,
                WorkflowRunStatus.SKIPPED,
                WorkflowRunStatus.MISSED,
            }
        ),
        WorkflowRunStatus.NOTIFIED: frozenset(
            {
                WorkflowRunStatus.NOTIFIED,
                WorkflowRunStatus.SNOOZED,
                WorkflowRunStatus.IN_PROGRESS,
                WorkflowRunStatus.COMPLETED,
                WorkflowRunStatus.SKIPPED,
                WorkflowRunStatus.MISSED,
            }
        ),
        WorkflowRunStatus.SNOOZED: frozenset(
            {
                WorkflowRunStatus.NOTIFIED,
                WorkflowRunStatus.SNOOZED,
                WorkflowRunStatus.IN_PROGRESS,
                WorkflowRunStatus.COMPLETED,
                WorkflowRunStatus.SKIPPED,
                WorkflowRunStatus.MISSED,
            }
        ),
        WorkflowRunStatus.IN_PROGRESS: frozenset(
            {WorkflowRunStatus.COMPLETED, WorkflowRunStatus.SKIPPED, WorkflowRunStatus.MISSED}
        ),
        WorkflowRunStatus.COMPLETED: frozenset(),
        WorkflowRunStatus.SKIPPED: frozenset(),
        WorkflowRunStatus.MISSED: frozenset({WorkflowRunStatus.IN_PROGRESS, WorkflowRunStatus.COMPLETED}),
    },
}

VAGUE_PREFIXES = ("work on ", "look into ", "check ", "handle ", "do ", "misc ")


def require_non_empty(value: str, field_name: str, *, max_length: int = 500) -> str:
    """Validate and normalize a required string field."""
    if not isinstance(value, str):
        raise DomainValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise DomainValidationError(f"{field_name} cannot be empty.")
    if len(cleaned) > max_length:
        raise DomainValidationError(f"{field_name} exceeds {max_length} characters.")
    return cleaned


def normalize_optional_text(value: str | None, field_name: str, *, max_length: int = 4000) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DomainValidationError(f"{field_name} must be a string or null.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise DomainValidationError(f"{field_name} exceeds {max_length} characters.")
    return cleaned


def validate_iso_date(value: str | None, field_name: str, *, required: bool = False) -> str | None:
    if value is None or value == "":
        if required:
            raise DomainValidationError(f"{field_name} is required (YYYY-MM-DD).")
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise DomainValidationError(f"{field_name} must be in YYYY-MM-DD format (got {value!r}).")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise DomainValidationError(f"{field_name} is not a valid calendar date: {value!r}.") from exc
    return value


def validate_iso_datetime(value: str, field_name: str) -> str:
    if not isinstance(value, str):
        raise DomainValidationError(f"{field_name} must be an ISO-8601 timestamp string.")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise DomainValidationError(f"{field_name} must be a valid ISO-8601 timestamp: {value!r}.") from exc
    if dt.tzinfo is None:
        raise DomainValidationError(f"{field_name} must include a timezone offset.")
    return value


def validate_transition(entity_type: str, current: StrEnum, target: StrEnum) -> None:
    """Ensure an entity's status transition is explicitly permitted."""
    if current == target:
        return
    allowed = TRANSITIONS[entity_type].get(current, frozenset())
    if target not in allowed:
        raise DomainValidationError(
            f"Invalid {entity_type} status transition: {current.value!r} -> {target.value!r}."
        )


def validate_reflection_adjustments(adjustments: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = tuple(require_non_empty(item, "adjustment", max_length=400) for item in adjustments)
    if len(cleaned) > 3:
        raise DomainValidationError("Reflections may suggest at most 3 practical adjustments.")
    return cleaned


def objective_outcome_hint(title: str) -> str | None:
    """Return an advisory hint when an objective sounds activity-based rather than outcome-based."""
    lower = title.strip().lower()
    if any(lower.startswith(prefix) for prefix in VAGUE_PREFIXES):
        return (
            "Consider phrasing this as a concrete outcome or evidence to produce rather than a generic activity."
        )
    return None
