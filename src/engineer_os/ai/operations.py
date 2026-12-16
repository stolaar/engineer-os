"""Structured AI operation proposal schema, validation, and confirmation-gated application."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from engineer_os.domain.models import (
    ActivityKind,
    BlockerStatus,
    CommitmentStatus,
    ObjectiveRank,
    ObjectiveStatus,
    Priority,
    Provenance,
    RiskStatus,
    WaitingStatus,
)
from engineer_os.domain.validation import (
    DomainValidationError,
    require_non_empty,
    validate_iso_date,
)
from engineer_os.storage.sqlite_store import WorkspaceStore


OPERATION_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["assistant_message", "questions", "proposed_operations"],
    "properties": {
        "assistant_message": {"type": "string"},
        "questions": {"type": "array", "items": {"type": "string"}},
        "proposed_operations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["op"],
                "properties": {
                    "op": {
                        "type": "string",
                        "enum": [
                            "CreateResponsibility",
                            "UpdateResponsibility",
                            "CreateCommitment",
                            "CompleteCommitment",
                            "CreateWaitingItem",
                            "ResolveWaitingItem",
                            "ScheduleFollowUp",
                            "SetDailyObjective",
                            "CompleteObjective",
                            "CarryForwardObjective",
                            "RecordProgress",
                            "CreateBlocker",
                            "ResolveBlocker",
                            "CreateRisk",
                            "MitigateRisk",
                            "CreateAction",
                        ],
                    },
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "stakeholder": {"type": "string"},
                    "owner": {"type": "string"},
                    "due_date": {"type": "string"},
                    "follow_up_date": {"type": "string"},
                    "target_date": {"type": "string"},
                    "rank": {"type": "string", "enum": ["primary", "secondary"]},
                    "priority": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                    "next_action": {"type": "string"},
                    "first_action": {"type": "string"},
                    "mitigation_action": {"type": "string"},
                    "kind": {"type": "string", "enum": ["progress", "interruption", "communication", "note"]},
                    "summary": {"type": "string"},
                    "note": {"type": "string"},
                    "record_progress": {"type": "boolean"},
                    "responsibility_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "objective_id": {"type": "string"},
                },
            },
        },
    },
}

ALLOWED_OPS = frozenset(OPERATION_RESPONSE_SCHEMA["properties"]["proposed_operations"]["items"]["properties"]["op"]["enum"])


class OperationValidationError(ValueError):
    """Raised when an AI proposal violates the operation schema or workspace integrity."""


@dataclass(frozen=True)
class ProposedOperation:
    op: str
    params: dict[str, Any]

    def summary_line(self) -> str:
        p = self.params
        if self.op == "CreateCommitment":
            due = f" (due {p['due_date']})" if p.get("due_date") else ""
            return f"CreateCommitment: '{p['title']}' to {p['stakeholder']}{due}"
        if self.op == "CompleteCommitment":
            return f"CompleteCommitment: [{p['id']}]"
        if self.op == "CreateWaitingItem":
            return f"CreateWaitingItem: '{p['title']}' on {p['owner']} (follow-up {p['follow_up_date']})"
        if self.op == "ResolveWaitingItem":
            return f"ResolveWaitingItem: [{p['id']}]"
        if self.op == "ScheduleFollowUp":
            return f"ScheduleFollowUp: [{p['id']}] -> {p['follow_up_date']}"
        if self.op == "SetDailyObjective":
            return f"SetDailyObjective ({p['rank']}, {p['target_date']}): {p['title']}"
        if self.op == "CompleteObjective":
            return f"CompleteObjective: [{p['id']}]"
        if self.op == "CarryForwardObjective":
            return f"CarryForwardObjective: [{p['id']}] -> {p['target_date']}"
        if self.op == "CreateResponsibility":
            return f"CreateResponsibility: {p['title']}"
        if self.op == "UpdateResponsibility":
            return f"UpdateResponsibility: [{p['id']}]"
        if self.op == "RecordProgress":
            return f"RecordProgress ({p['kind']}): {p['summary']}"
        if self.op == "CreateBlocker":
            return f"CreateBlocker: {p['title']}"
        if self.op == "ResolveBlocker":
            return f"ResolveBlocker: [{p['id']}]"
        if self.op == "CreateRisk":
            return f"CreateRisk: {p['title']}"
        if self.op == "MitigateRisk":
            return f"MitigateRisk: [{p['id']}] -> {p['mitigation_action']}"
        if self.op == "CreateAction":
            return f"CreateAction: {p['title']}"
        return f"{self.op}: {p}"


@dataclass(frozen=True)
class ValidatedProposal:
    assistant_message: str
    questions: tuple[str, ...]
    operations: tuple[ProposedOperation, ...]


@dataclass(frozen=True)
class AppliedOperation:
    op: str
    entity_id: str
    detail: str


def _optional_fk(
    raw: dict[str, Any],
    store: WorkspaceStore,
) -> tuple[str | None, str | None, str | None]:
    resp_id = raw.get("responsibility_id")
    proj_id = raw.get("project_id")
    obj_id = raw.get("objective_id")
    if resp_id is not None:
        store.get_responsibility(str(resp_id))
    if proj_id is not None:
        store.get_project(str(proj_id))
    if obj_id is not None:
        store.get_objective(str(obj_id))
    return (
        str(resp_id) if resp_id is not None else None,
        str(proj_id) if proj_id is not None else None,
        str(obj_id) if obj_id is not None else None,
    )


def _priority(raw: dict[str, Any], default: Priority = Priority.MEDIUM) -> Priority:
    val = raw.get("priority")
    if val is None:
        return default
    try:
        return Priority(str(val))
    except ValueError as exc:
        raise OperationValidationError(f"Invalid priority {val!r}.") from exc


def validate_operations(
    raw_payload: dict[str, Any],
    store: WorkspaceStore,
    *,
    default_date: date,
) -> ValidatedProposal:
    """Validate structured AI response and every proposed operation against domain rules & existing IDs."""
    if not isinstance(raw_payload, dict):
        raise OperationValidationError("AI response must be a JSON object.")

    msg = raw_payload.get("assistant_message")
    if not isinstance(msg, str) or not msg.strip():
        raise OperationValidationError("assistant_message must be a non-empty string.")

    raw_questions = raw_payload.get("questions", [])
    if not isinstance(raw_questions, list) or not all(isinstance(q, str) for q in raw_questions):
        raise OperationValidationError("questions must be a list of strings.")

    raw_ops = raw_payload.get("proposed_operations", [])
    if not isinstance(raw_ops, list):
        raise OperationValidationError("proposed_operations must be a list.")

    validated_ops: list[ProposedOperation] = []
    for idx, item in enumerate(raw_ops):
        if not isinstance(item, dict):
            raise OperationValidationError(f"proposed_operations[{idx}] must be an object.")
        op = item.get("op")
        if not isinstance(op, str) or op not in ALLOWED_OPS:
            raise OperationValidationError(f"Unsupported or disallowed operation: {op!r}.")

        try:
            params: dict[str, Any] = {}
            resp_id, proj_id, obj_id = _optional_fk(item, store)

            if op == "CreateResponsibility":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                params["description"] = str(item.get("description") or "")
                params["priority"] = _priority(item)
                params["next_action"] = item.get("next_action")
            elif op == "UpdateResponsibility":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_responsibility(target_id)
                params["id"] = target_id
                params["next_action"] = item.get("next_action")
                params["description"] = item.get("description")
                params["priority"] = _priority(item) if "priority" in item else None
                params["record_progress"] = bool(item.get("record_progress", False))
            elif op == "CreateCommitment":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                stakeholder_raw = str(item.get("stakeholder") or item.get("owner") or "").strip()
                params["stakeholder"] = stakeholder_raw or "unspecified"
                params["description"] = str(item.get("description") or "")
                params["priority"] = _priority(item)
                params["due_date"] = validate_iso_date(item.get("due_date"), "due_date")
                params["follow_up_date"] = validate_iso_date(item.get("follow_up_date"), "follow_up_date")
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
            elif op == "CompleteCommitment":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_commitment(target_id)
                params["id"] = target_id
                params["note"] = item.get("note")
            elif op == "CreateWaitingItem":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                owner_raw = str(item.get("owner") or item.get("stakeholder") or "").strip()
                params["owner"] = owner_raw or "unspecified"
                params["follow_up_date"] = validate_iso_date(
                    item.get("follow_up_date") or default_date.isoformat(), "follow_up_date", required=True
                )
                params["due_date"] = validate_iso_date(item.get("due_date"), "due_date")
                params["description"] = str(item.get("description") or "")
                params["priority"] = _priority(item)
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
            elif op == "ResolveWaitingItem":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_waiting_item(target_id)
                params["id"] = target_id
            elif op == "ScheduleFollowUp":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_waiting_item(target_id)
                params["id"] = target_id
                params["follow_up_date"] = validate_iso_date(item.get("follow_up_date"), "follow_up_date", required=True)
            elif op == "SetDailyObjective":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                params["target_date"] = validate_iso_date(
                    item.get("target_date") or default_date.isoformat(), "target_date", required=True
                )
                rank_val = str(item.get("rank") or "primary")
                params["rank"] = ObjectiveRank(rank_val)
                params["first_action"] = item.get("first_action")
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
            elif op == "CompleteObjective":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_objective(target_id)
                params["id"] = target_id
            elif op == "CarryForwardObjective":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_objective(target_id)
                params["id"] = target_id
                params["target_date"] = validate_iso_date(
                    item.get("target_date") or default_date.isoformat(), "target_date", required=True
                )
            elif op == "RecordProgress":
                params["summary"] = require_non_empty(item.get("summary") or item.get("title", ""), "summary")
                kind_val = str(item.get("kind") or "progress")
                params["kind"] = ActivityKind(kind_val)
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
                params["objective_id"] = obj_id
            elif op == "CreateBlocker":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                params["description"] = str(item.get("description") or "")
                params["priority"] = _priority(item, default=Priority.HIGH)
                params["owner_or_escalation"] = item.get("owner")
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
                params["objective_id"] = obj_id
            elif op == "ResolveBlocker":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_blocker(target_id)
                params["id"] = target_id
            elif op == "CreateRisk":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                params["description"] = str(item.get("description") or "")
                params["priority"] = _priority(item)
                params["mitigation_action"] = item.get("mitigation_action")
                params["follow_up_date"] = validate_iso_date(item.get("follow_up_date"), "follow_up_date")
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
            elif op == "MitigateRisk":
                target_id = require_non_empty(item.get("id", ""), "id")
                store.get_risk(target_id)
                params["id"] = target_id
                params["mitigation_action"] = require_non_empty(item.get("mitigation_action", ""), "mitigation_action")
                params["follow_up_date"] = validate_iso_date(item.get("follow_up_date"), "follow_up_date")
            elif op == "CreateAction":
                params["title"] = require_non_empty(item.get("title", ""), "title")
                params["priority"] = _priority(item)
                params["due_date"] = validate_iso_date(item.get("due_date"), "due_date")
                params["responsibility_id"] = resp_id
                params["project_id"] = proj_id
                params["objective_id"] = obj_id

            validated_ops.append(ProposedOperation(op=op, params=params))
        except (DomainValidationError, ValueError) as exc:
            raise OperationValidationError(f"proposed_operations[{idx}] ({op}): {exc}") from exc

    return ValidatedProposal(
        assistant_message=msg.strip(),
        questions=tuple(q.strip() for q in raw_questions if q.strip()),
        operations=tuple(validated_ops),
    )


def apply_confirmed_operations(
    operations: tuple[ProposedOperation, ...] | list[ProposedOperation],
    store: WorkspaceStore,
    *,
    actor: str = "user_confirmed_ai_proposal",
) -> list[AppliedOperation]:
    """Apply already-validated operations after explicit human confirmation."""
    applied: list[AppliedOperation] = []
    prov = Provenance.AI_SUGGESTED_CONFIRMED
    for item in operations:
        p = item.params
        op = item.op
        if op == "CreateResponsibility":
            created = store.create_responsibility(
                p["title"],
                description=p["description"],
                priority=p["priority"],
                next_action=p["next_action"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, created.id, created.title))
        elif op == "UpdateResponsibility":
            updated = store.update_responsibility(
                p["id"],
                priority=p["priority"],
                next_action=p["next_action"],
                description=p["description"],
                record_progress_now=p["record_progress"],
                actor=actor,
            )
            applied.append(AppliedOperation(op, updated.id, updated.title))
        elif op == "CreateCommitment":
            created_c = store.create_commitment(
                p["title"],
                p["stakeholder"],
                description=p["description"],
                priority=p["priority"],
                due_date=p["due_date"],
                follow_up_date=p["follow_up_date"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, created_c.id, created_c.title))
        elif op == "CompleteCommitment":
            upd_c = store.transition_commitment(p["id"], CommitmentStatus.FULFILLED, note=p["note"], actor=actor)
            applied.append(AppliedOperation(op, upd_c.id, upd_c.title))
        elif op == "CreateWaitingItem":
            created_w = store.create_waiting_item(
                p["title"],
                p["owner"],
                follow_up_date=p["follow_up_date"],
                due_date=p["due_date"],
                description=p["description"],
                priority=p["priority"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, created_w.id, created_w.title))
        elif op == "ResolveWaitingItem":
            upd_w = store.transition_waiting_item(p["id"], WaitingStatus.RESOLVED, actor=actor)
            applied.append(AppliedOperation(op, upd_w.id, upd_w.title))
        elif op == "ScheduleFollowUp":
            upd_fu = store.record_waiting_followup(p["id"], next_follow_up_date=p["follow_up_date"], actor=actor)
            applied.append(AppliedOperation(op, upd_fu.id, f"follow-up {upd_fu.follow_up_date}"))
        elif op == "SetDailyObjective":
            created_o = store.create_objective(
                p["title"],
                p["target_date"],
                rank=p["rank"],
                first_action=p["first_action"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, created_o.id, created_o.title))
        elif op == "CompleteObjective":
            upd_o = store.transition_objective(p["id"], ObjectiveStatus.COMPLETED, actor=actor)
            applied.append(AppliedOperation(op, upd_o.id, upd_o.title))
        elif op == "CarryForwardObjective":
            carried = store.carry_forward_objective(p["id"], p["target_date"], actor=actor)
            applied.append(AppliedOperation(op, carried.id, carried.title))
        elif op == "RecordProgress":
            ev = store.record_activity(
                p["summary"],
                kind=p["kind"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                objective_id=p["objective_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, ev.id, ev.summary))
        elif op == "CreateBlocker":
            blk = store.create_blocker(
                p["title"],
                description=p["description"],
                priority=p["priority"],
                owner_or_escalation=p["owner_or_escalation"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                objective_id=p["objective_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, blk.id, blk.title))
        elif op == "ResolveBlocker":
            upd_b = store.transition_blocker(p["id"], BlockerStatus.RESOLVED, actor=actor)
            applied.append(AppliedOperation(op, upd_b.id, upd_b.title))
        elif op == "CreateRisk":
            rk = store.create_risk(
                p["title"],
                description=p["description"],
                priority=p["priority"],
                mitigation_action=p["mitigation_action"],
                follow_up_date=p["follow_up_date"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, rk.id, rk.title))
        elif op == "MitigateRisk":
            upd_r = store.update_risk(
                p["id"],
                status=RiskStatus.MITIGATING,
                mitigation_action=p["mitigation_action"],
                follow_up_date=p["follow_up_date"],
                actor=actor,
            )
            applied.append(AppliedOperation(op, upd_r.id, upd_r.title))
        elif op == "CreateAction":
            act = store.create_action(
                p["title"],
                priority=p["priority"],
                due_date=p["due_date"],
                responsibility_id=p["responsibility_id"],
                project_id=p["project_id"],
                objective_id=p["objective_id"],
                provenance=prov,
                actor=actor,
            )
            applied.append(AppliedOperation(op, act.id, act.title))
    return applied
