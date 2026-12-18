"""Graph, stakeholder network, and lifecycle movement data builder for Engineer OS."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date
from typing import Any

from engineer_os.config import WorkspaceConfig
from engineer_os.storage.sqlite_store import WorkspaceStore


ENTITY_TABLE_META: tuple[tuple[str, str, str], ...] = (
    ("responsibilities", "responsibility", "Responsibility"),
    ("projects", "project", "Project"),
    ("objectives", "objective", "Objective"),
    ("commitments", "commitment", "Commitment"),
    ("waiting_items", "waiting", "Waiting item"),
    ("blockers", "blocker", "Blocker"),
    ("risks", "risk", "Risk"),
    ("actions", "action", "Action"),
    ("decisions", "decision", "Decision"),
    ("activities", "activity", "Activity"),
)

COMPLETED_STATUSES = frozenset({"completed", "fulfilled", "resolved", "mitigated", "closed", "done", "agreed"})
CARRIED_STATUSES = frozenset({"carried_forward", "snoozed", "followed_up", "deferred", "renegotiated", "paused"})
BLOCKED_STATUSES = frozenset({"blocked", "escalated", "realized", "missed"})
DROPPED_STATUSES = frozenset({"dropped", "cancelled", "skipped", "archived", "superseded"})


def _status_bucket(status: str, *, due_date: str | None = None, today_iso: str = "") -> str:
    s = (status or "").lower()
    if s in COMPLETED_STATUSES:
        return "completed"
    if s in DROPPED_STATUSES:
        return "dropped"
    if s in BLOCKED_STATUSES:
        return "blocked"
    if due_date and today_iso and due_date < today_iso and s in ("open", "planned", "in_progress", "pending"):
        return "blocked"
    if s in CARRIED_STATUSES:
        return "carried"
    return "active"


def _slugify_person(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return f"person:{cleaned or 'unknown'}"


def _extract_day(iso_str: str | None) -> str | None:
    if not iso_str or len(iso_str) < 10:
        return None
    return iso_str[:10]


def _parse_details(raw_json: str | None) -> dict[str, Any]:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        return {"raw": raw_json}


def _stage_label(bucket: str) -> str:
    return {
        "active": "Open / In progress",
        "carried": "Carried / Waiting",
        "blocked": "Blocked / Overdue",
        "completed": "Completed / Resolved",
        "dropped": "Dropped / Cancelled",
    }.get(bucket, "Open / In progress")


def build_workspace_graph(
    store: WorkspaceStore,
    config: WorkspaceConfig,
    *,
    today: date | None = None,
    available_workspaces: list[str] | None = None,
) -> dict[str, Any]:
    """Assemble nodes, directed edges, audit timeline, and lifecycle flows from SQLite state."""
    exported = store.export_data()
    tables: dict[str, list[dict[str, Any]]] = exported["tables"]
    today_iso = (today or date.today()).isoformat()

    nodes: list[dict[str, Any]] = []
    node_ids: set[str] = set()
    edges: list[dict[str, Any]] = []
    edge_keys: set[tuple[str, str, str]] = set()
    people_map: dict[str, dict[str, Any]] = {}

    def add_edge(source: str, target: str, kind: str, label: str) -> None:
        if not source or not target or source == target:
            return
        key = (source, target, kind)
        if key in edge_keys:
            return
        edge_keys.add(key)
        edges.append({"source": source, "target": target, "kind": kind, "label": label})

    def ensure_person(raw_name: str | None, occurred_day: str | None) -> str | None:
        if not raw_name:
            return None
        name = raw_name.strip()
        if not name or name.lower() == "unspecified":
            return None
        pid = _slugify_person(name)
        if pid not in people_map:
            people_map[pid] = {
                "id": pid,
                "type": "person",
                "type_label": "Person",
                "title": name,
                "description": "",
                "status": "active",
                "status_bucket": "active",
                "priority": "medium",
                "date": occurred_day or today_iso,
                "created_at": "",
                "updated_at": "",
                "provenance": "system_recorded",
                "people": [name],
                "meta": {},
            }
        elif occurred_day and (not people_map[pid]["date"] or occurred_day > people_map[pid]["date"]):
            people_map[pid]["date"] = occurred_day
        return pid

    # 1. Build entity nodes
    pending_fk_edges: list[tuple[str, str, str, str]] = []
    entity_lookup: dict[str, dict[str, Any]] = {}

    for table_name, entity_type, type_label in ENTITY_TABLE_META:
        for row in tables.get(table_name, []):
            eid = str(row["id"])
            title = str(row.get("title") or row.get("summary") or eid)
            status = str(row.get("status") or row.get("kind") or "active")
            priority = str(row.get("priority") or "medium")
            due_date = row.get("due_date")
            follow_up_date = row.get("follow_up_date")
            target_date = row.get("target_date")
            primary_day = (
                _extract_day(target_date)
                or _extract_day(row.get("occurred_at"))
                or _extract_day(due_date)
                or _extract_day(follow_up_date)
                or _extract_day(row.get("created_at"))
                or today_iso
            )
            bucket = (
                "completed"
                if entity_type == "activity"
                else _status_bucket(status, due_date=due_date, today_iso=today_iso)
            )

            linked_people: list[str] = []
            for person_field, edge_kind, edge_label in (
                ("stakeholder", "promised_to", "promised to"),
                ("owner", "waiting_on", "waiting on"),
                ("owner_or_escalation", "escalated_to", "escalated to"),
            ):
                p_val = row.get(person_field)
                if p_val:
                    pid = ensure_person(str(p_val), primary_day)
                    if pid:
                        linked_people.append(str(p_val).strip())
                        pending_fk_edges.append((eid, pid, edge_kind, edge_label))

            if row.get("stakeholders"):
                for part in str(row["stakeholders"]).split(","):
                    pid = ensure_person(part, primary_day)
                    if pid:
                        linked_people.append(part.strip())
                        pending_fk_edges.append((eid, pid, "stakeholder", "involves"))

            meta: dict[str, Any] = {}
            for key in (
                "rank",
                "target_date",
                "due_date",
                "follow_up_date",
                "first_action",
                "next_action",
                "mitigation_action",
                "acceptance_criteria",
                "stakeholder",
                "owner",
                "owner_or_escalation",
                "kind",
                "carried_from_id",
                "completed_at",
                "resolved_at",
                "closed_at",
            ):
                val = row.get(key)
                if val is not None and val != "":
                    meta[key] = val

            node = {
                "id": eid,
                "type": entity_type,
                "type_label": type_label,
                "title": title,
                "description": str(row.get("description") or ""),
                "status": status,
                "status_bucket": bucket,
                "priority": priority,
                "date": primary_day,
                "created_at": str(row.get("created_at") or ""),
                "updated_at": str(row.get("updated_at") or row.get("created_at") or ""),
                "provenance": str(row.get("provenance") or ""),
                "people": sorted(set(linked_people)),
                "meta": meta,
            }
            nodes.append(node)
            node_ids.add(eid)
            entity_lookup[eid] = node

            # Queue foreign-key edges
            if row.get("responsibility_id"):
                pending_fk_edges.append((eid, str(row["responsibility_id"]), "responsibility", "under"))
            if row.get("project_id"):
                pending_fk_edges.append((eid, str(row["project_id"]), "project", "part of"))
            if row.get("objective_id"):
                edge_label = "blocks" if entity_type == "blocker" else "supports"
                edge_kind = "blocks" if entity_type == "blocker" else "objective"
                pending_fk_edges.append((eid, str(row["objective_id"]), edge_kind, edge_label))
            if row.get("risk_id"):
                pending_fk_edges.append((eid, str(row["risk_id"]), "mitigates", "mitigates"))
            if row.get("carried_from_id"):
                pending_fk_edges.append((str(row["carried_from_id"]), eid, "carried_from", "carried to"))

    # Add deduplicated person nodes
    for pid in sorted(people_map):
        nodes.append(people_map[pid])
        node_ids.add(pid)
        entity_lookup[pid] = people_map[pid]

    # Resolve edges where both endpoints exist
    for src, dst, kind, label in pending_fk_edges:
        if src in node_ids and dst in node_ids:
            add_edge(src, dst, kind, label)

    # 2. Parse audit log entries
    audit_events: list[dict[str, Any]] = []
    entity_history: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in tables.get("audit_log", []):
        details = _parse_details(row.get("details_json"))
        eid = str(row["entity_id"])
        entity_node = entity_lookup.get(eid)
        ev = {
            "id": int(row["id"]),
            "entity_type": str(row["entity_type"]),
            "entity_id": eid,
            "entity_title": entity_node["title"] if entity_node else eid,
            "action": str(row["action"]),
            "actor": str(row["actor"]),
            "details": details,
            "created_at": str(row["created_at"]),
            "date": _extract_day(str(row["created_at"])) or today_iso,
        }
        audit_events.append(ev)
        entity_history[eid].append(ev)

    audit_events.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)

    # 3. Workflow runs (for daily swimlane context)
    workflow_runs = sorted(
        tables.get("workflow_runs", []),
        key=lambda r: (str(r.get("scheduled_date") or ""), str(r.get("checkpoint") or "")),
    )

    # 4. Compute lifecycle flow (Origin -> Intermediate / Current -> Outcome) for Sankey view
    type_to_bucket: dict[tuple[str, str], list[str]] = defaultdict(list)
    transition_links: dict[tuple[str, str], list[str]] = defaultdict(list)

    for node in nodes:
        if node["type"] in ("person", "activity"):
            continue
        origin = node["type_label"]
        outcome = _stage_label(node["status_bucket"])
        hist = entity_history.get(node["id"], [])

        # Determine whether item passed through a carried/blocked/escalated intermediate stage
        intermediate: str | None = None
        if node["meta"].get("carried_from_id") or node["status"] == "carried_forward":
            intermediate = "Carried forward"
        elif any(
            ev["action"] in ("escalate", "snooze") or ev["details"].get("to") in ("escalated", "blocked")
            for ev in hist
        ):
            intermediate = "Escalated / Blocked"
        elif any(
            ev["action"] in ("follow_up", "carry_forward", "mitigate")
            or ev["details"].get("to") in ("followed_up", "mitigating", "in_progress")
            for ev in hist
        ):
            intermediate = "Active / Followed up"
        else:
            intermediate = "Direct flow"

        type_to_bucket[(origin, intermediate)].append(node["id"])
        transition_links[(intermediate, outcome)].append(node["id"])

    flow_links: list[dict[str, Any]] = []
    for (src, dst), ids in sorted(type_to_bucket.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        flow_links.append({"stage": 0, "source": src, "target": dst, "count": len(ids), "entity_ids": ids})
    for (src, dst), ids in sorted(transition_links.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        flow_links.append({"stage": 1, "source": src, "target": dst, "count": len(ids), "entity_ids": ids})

    # 5. Summary stats
    type_counts = Counter(n["type"] for n in nodes)
    bucket_counts = Counter(n["status_bucket"] for n in nodes if n["type"] != "person")

    return {
        "workspace": {
            "name": config.name,
            "timezone": config.schedule.timezone,
            "local_date": today_iso,
            "paused_until": config.schedule.paused_until,
            "available_workspaces": available_workspaces or [config.name],
        },
        "nodes": nodes,
        "edges": edges,
        "audit_events": audit_events,
        "workflow_runs": workflow_runs,
        "flow": {
            "links": flow_links,
        },
        "summary": {
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "total_audit_events": len(audit_events),
            "by_type": dict(type_counts),
            "by_status_bucket": dict(bucket_counts),
            "people": sorted(p["title"] for p in people_map.values()),
        },
    }
