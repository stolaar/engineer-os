#!/usr/bin/env python3
"""Validate a structured PR review JSON payload and render a styled HTML report."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse


TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "assets" / "review_template.html"
DEFAULT_PUBLISH_URL = "http://127.0.0.1:3902"
PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
BITBUCKET_PR_URL_RE = re.compile(r"(https://bitbucket\.org/[^/?#]+/[^/?#]+/pull-requests/\d+)(?:/[^?#]*)?(?:[?#].*)?")

VERDICTS = {
    "pass": "Meets requirements",
    "changes_required": "Changes required",
    "blocked": "Blocked",
    "incomplete": "Incomplete context",
}

REQUIREMENT_STATUSES = {
    "met": ("Met", "pass"),
    "partially_met": ("Partially met", "warn"),
    "not_met": ("Not met", "fail"),
    "cannot_verify": ("Cannot verify", "neutral"),
}

FINDING_SEVERITIES = {
    "critical": ("Critical", "fail", 0),
    "high": ("High", "fail", 1),
    "medium": ("Medium", "warn", 2),
    "low": ("Low", "neutral", 3),
}

FINDING_CATEGORIES = {
    "confirmed_issue": ("Confirmed issue", 0),
    "potential_risk": ("Potential risk", 1),
}

OOS_RISKS = {
    "harmless": ("Harmless", "neutral"),
    "risky": ("Risky", "fail"),
    "separate_ticket": ("Needs own ticket", "warn"),
}

OOS_RECOMMENDATIONS = {
    "keep": ("Keep", "pass"),
    "split": ("Split into ticket", "warn"),
    "revert": ("Revert", "fail"),
}

BOUNDARY_TYPES = {
    "api_contract": "API contract",
    "event_schema": "Event schema",
    "database": "Database",
    "shared_dependency": "Shared dependency",
    "configuration": "Configuration",
    "deployment_order": "Deployment order",
    "other": "Other",
}

RELATIONSHIP_STATUSES = {
    "compatible": ("Compatible", "pass"),
    "needs_coordination": ("Needs coordination", "warn"),
    "breaking": ("Breaking", "fail"),
}

SOURCE_TYPES = {
    "ticket": "Jira ticket",
    "subtask": "Subtask",
    "linked_issue": "Linked issue",
    "confluence": "Confluence page",
    "pull_request": "Pull request",
    "other": "Other",
}

SOURCE_STATUSES = {
    "read": ("Read", "pass"),
    "unreadable": ("Unreadable", "fail"),
}

ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "title",
        "verdict",
        "summary",
        "reviewed_at",
        "ticket",
        "pull_requests",
        "sources",
        "requirements",
        "findings",
        "out_of_scope",
        "relationships",
        "missing_changes",
        "unverified_assumptions",
    }
)


class ValidationError(ValueError):
    """Raised when the input JSON fails schema validation."""


def esc(value: str) -> str:
    return html.escape(value, quote=True)


def validate_url(value: Any, path: str, errors: list[str]) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        errors.append(f"{path}: must be a string URL")
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        errors.append(f"{path}: must be an http or https URL")
        return None
    return value.strip()


def require_non_empty_str(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{path}.{key}: required non-empty string")
        return ""
    return value.strip()


def optional_str(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> str | None:
    value = obj.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        errors.append(f"{path}.{key}: must be a string")
        return None
    stripped = value.strip()
    return stripped or None


def require_enum(
    obj: dict[str, Any],
    key: str,
    allowed: dict[str, Any],
    path: str,
    errors: list[str],
    default: str | None = None,
) -> str:
    value = obj.get(key, default)
    if not isinstance(value, str) or value not in allowed:
        choices = ", ".join(sorted(allowed))
        errors.append(f"{path}.{key}: must be one of {choices}")
        return default or next(iter(allowed))
    return value


def require_str_list(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> list[str]:
    value = obj.get(key)
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, list) and value:
        cleaned: list[str] = []
        for idx, item in enumerate(value):
            if not isinstance(item, str) or not item.strip():
                errors.append(f"{path}.{key}[{idx}]: must be a non-empty string")
            else:
                cleaned.append(item.strip())
        return cleaned
    errors.append(f"{path}.{key}: required non-empty string or list of non-empty strings")
    return []


def pr_reference(pr: dict[str, str | None]) -> str:
    return f'{pr["repo"]} {pr["id"]}'


def validate_location(
    value: Any,
    path: str,
    pr_refs: dict[str, dict[str, str | None]],
    errors: list[str],
) -> dict[str, Any]:
    location: dict[str, Any] = {"pr": "", "file": "", "line": 0, "line_end": None}
    if not isinstance(value, dict):
        errors.append(f"{path}: required object with pr, file and line")
        return location
    location["pr"] = require_non_empty_str(value, "pr", path, errors)
    location["file"] = require_non_empty_str(value, "file", path, errors)
    line = value.get("line")
    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        errors.append(f"{path}.line: required positive integer")
    else:
        location["line"] = line
    line_end = value.get("line_end")
    if line_end is not None:
        if isinstance(line_end, bool) or not isinstance(line_end, int) or line_end < location["line"]:
            errors.append(f"{path}.line_end: must be an integer greater than or equal to line")
        else:
            location["line_end"] = line_end
    if location["pr"] and pr_refs and location["pr"] not in pr_refs:
        choices = ", ".join(sorted(pr_refs))
        errors.append(f"{path}.pr: must match a reviewed pull request ({choices})")
    return location


def validate_list_field(data: dict[str, Any], key: str, errors: list[str]) -> list[Any]:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"{key}: must be a list")
        return []
    return value


def validate_review(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError("Root JSON value must be an object.")

    errors: list[str] = []
    unknown = sorted(set(raw.keys()) - ALLOWED_TOP_LEVEL_KEYS)
    if unknown:
        errors.append(f"Unknown top-level keys: {', '.join(unknown)}")

    title = require_non_empty_str(raw, "title", "review", errors)
    verdict = require_enum(raw, "verdict", VERDICTS, "review", errors)
    summary = require_non_empty_str(raw, "summary", "review", errors)
    reviewed_at = optional_str(raw, "reviewed_at", "review", errors)
    if not reviewed_at:
        reviewed_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    ticket_raw = raw.get("ticket")
    ticket: dict[str, str | None] | None = None
    if ticket_raw is not None:
        if not isinstance(ticket_raw, dict):
            errors.append("ticket: must be an object or null")
        else:
            ticket = {
                "key": require_non_empty_str(ticket_raw, "key", "ticket", errors),
                "title": optional_str(ticket_raw, "title", "ticket", errors),
                "url": validate_url(ticket_raw.get("url"), "ticket.url", errors),
            }

    pull_requests: list[dict[str, str | None]] = []
    for idx, item in enumerate(validate_list_field(raw, "pull_requests", errors)):
        path = f"pull_requests[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        pr_id = item.get("id")
        if isinstance(pr_id, int) and not isinstance(pr_id, bool):
            pr_id_str = f"#{pr_id}"
        elif isinstance(pr_id, str) and pr_id.strip():
            pr_id_str = pr_id.strip()
        else:
            errors.append(f"{path}.id: required non-empty string or integer")
            pr_id_str = ""
        pull_requests.append(
            {
                "repo": require_non_empty_str(item, "repo", path, errors),
                "id": pr_id_str,
                "title": require_non_empty_str(item, "title", path, errors),
                "url": validate_url(item.get("url"), f"{path}.url", errors),
                "branch": optional_str(item, "branch", path, errors),
                "author": optional_str(item, "author", path, errors),
            }
        )

    pr_refs = {pr_reference(pr): pr for pr in pull_requests if pr["repo"] and pr["id"]}

    sources: list[dict[str, str | None]] = []
    for idx, item in enumerate(validate_list_field(raw, "sources", errors)):
        path = f"sources[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        sources.append(
            {
                "type": require_enum(item, "type", SOURCE_TYPES, path, errors),
                "title": require_non_empty_str(item, "title", path, errors),
                "ref": optional_str(item, "ref", path, errors),
                "url": validate_url(item.get("url"), f"{path}.url", errors),
                "status": require_enum(item, "status", SOURCE_STATUSES, path, errors, default="read"),
                "note": optional_str(item, "note", path, errors),
            }
        )

    requirements: list[dict[str, Any]] = []
    for idx, item in enumerate(validate_list_field(raw, "requirements", errors)):
        path = f"requirements[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        explicit_val = item.get("explicit", True)
        if not isinstance(explicit_val, bool):
            errors.append(f"{path}.explicit: must be a boolean")
            explicit_val = True
        req_id = optional_str(item, "id", path, errors) or f"R{idx + 1}"
        requirements.append(
            {
                "id": req_id,
                "requirement": require_non_empty_str(item, "requirement", path, errors),
                "source": require_non_empty_str(item, "source", path, errors),
                "explicit": explicit_val,
                "status": require_enum(item, "status", REQUIREMENT_STATUSES, path, errors),
                "evidence": require_str_list(item, "evidence", path, errors),
            }
        )

    findings: list[dict[str, Any]] = []
    for idx, item in enumerate(validate_list_field(raw, "findings", errors)):
        path = f"findings[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        findings.append(
            {
                "severity": require_enum(item, "severity", FINDING_SEVERITIES, path, errors),
                "title": require_non_empty_str(item, "title", path, errors),
                "category": require_enum(item, "category", FINDING_CATEGORIES, path, errors),
                "affected": require_str_list(item, "affected", path, errors),
                "explanation": require_non_empty_str(item, "explanation", path, errors),
                "evidence": require_non_empty_str(item, "evidence", path, errors),
                "recommended_action": require_non_empty_str(item, "recommended_action", path, errors),
                "location": validate_location(item.get("location"), f"{path}.location", pr_refs, errors),
                "comment": require_non_empty_str(item, "comment", path, errors),
            }
        )

    findings.sort(
        key=lambda f: (
            FINDING_SEVERITIES[f["severity"]][2],
            FINDING_CATEGORIES[f["category"]][1],
        )
    )
    for idx, finding in enumerate(findings):
        finding["id"] = f"F{idx + 1}"

    out_of_scope: list[dict[str, Any]] = []
    for idx, item in enumerate(validate_list_field(raw, "out_of_scope", errors)):
        path = f"out_of_scope[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        out_of_scope.append(
            {
                "pr": require_non_empty_str(item, "pr", path, errors),
                "files": require_str_list(item, "files", path, errors),
                "description": require_non_empty_str(item, "description", path, errors),
                "reason": require_non_empty_str(item, "reason", path, errors),
                "risk": require_enum(item, "risk", OOS_RISKS, path, errors),
                "recommendation": require_enum(item, "recommendation", OOS_RECOMMENDATIONS, path, errors),
            }
        )

    relationships: list[dict[str, str]] = []
    for idx, item in enumerate(validate_list_field(raw, "relationships", errors)):
        path = f"relationships[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        relationships.append(
            {
                "from_pr": require_non_empty_str(item, "from_pr", path, errors),
                "to_pr": require_non_empty_str(item, "to_pr", path, errors),
                "boundary": require_enum(item, "boundary", BOUNDARY_TYPES, path, errors),
                "description": require_non_empty_str(item, "description", path, errors),
                "status": require_enum(item, "status", RELATIONSHIP_STATUSES, path, errors, default="compatible"),
            }
        )

    missing_changes: list[dict[str, str | None]] = []
    for idx, item in enumerate(validate_list_field(raw, "missing_changes", errors)):
        path = f"missing_changes[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        missing_changes.append(
            {
                "description": require_non_empty_str(item, "description", path, errors),
                "repo": optional_str(item, "repo", path, errors),
                "related_requirement": optional_str(item, "related_requirement", path, errors),
                "impact": optional_str(item, "impact", path, errors),
            }
        )

    unverified_assumptions: list[dict[str, str]] = []
    for idx, item in enumerate(validate_list_field(raw, "unverified_assumptions", errors)):
        path = f"unverified_assumptions[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: must be an object")
            continue
        unverified_assumptions.append(
            {
                "assumption": require_non_empty_str(item, "assumption", path, errors),
                "owner_question": require_non_empty_str(item, "owner_question", path, errors),
            }
        )

    if errors:
        raise ValidationError("Invalid review payload:\n- " + "\n- ".join(errors))

    return {
        "title": title,
        "verdict": verdict,
        "summary": summary,
        "reviewed_at": reviewed_at,
        "ticket": ticket,
        "pull_requests": pull_requests,
        "sources": sources,
        "requirements": requirements,
        "findings": findings,
        "out_of_scope": out_of_scope,
        "relationships": relationships,
        "missing_changes": missing_changes,
        "unverified_assumptions": unverified_assumptions,
    }


def render_link(label: str, url: str | None, mono: bool = False) -> str:
    text = esc(label)
    cls = ' class="mono"' if mono else ""
    if url:
        return f'<a{cls} href="{esc(url)}" target="_blank" rel="noopener noreferrer">{text}</a>'
    if mono:
        return f'<span class="mono">{text}</span>'
    return text


def render_status_cell(label: str, tone: str) -> str:
    return f'<span class="status-cell status-cell--{tone}">{esc(label)}</span>'


def render_meta_line(review: dict[str, Any]) -> str:
    parts: list[str] = []
    ticket = review["ticket"]
    if ticket:
        key_html = render_link(ticket["key"], ticket["url"], mono=True)
        if ticket["title"]:
            parts.append(f'<span>Ticket: {key_html} ({esc(ticket["title"])})</span>')
        else:
            parts.append(f"<span>Ticket: {key_html}</span>")
    else:
        parts.append("<span>Integration review (no linked ticket)</span>")

    pr_count = len(review["pull_requests"])
    pr_word = "pull request" if pr_count == 1 else "pull requests"
    parts.append(f'<span class="tabular">{pr_count} {pr_word}</span>')
    parts.append(f'<span class="tabular">Reviewed {esc(review["reviewed_at"])}</span>')
    return "".join(parts)


def render_pull_requests(prs: list[dict[str, str | None]]) -> str:
    if not prs:
        return ""
    rows: list[str] = []
    for pr in prs:
        pr_ref = f'{pr["id"]} {pr["title"]}'
        link = render_link(pr_ref, pr["url"])
        branch = f'<code>{esc(pr["branch"])}</code>' if pr["branch"] else '<span class="cell-muted">Not specified</span>'
        author = esc(pr["author"]) if pr["author"] else '<span class="cell-muted">Not specified</span>'
        rows.append(
            "<tr>"
            f'<td class="cell-id">{esc(pr["repo"] or "")}</td>'
            f"<td>{link}</td>"
            f"<td>{branch}</td>"
            f"<td>{author}</td>"
            "</tr>"
        )
    return (
        '<div class="pr-strip">'
        '<h3 class="subsection-heading">Reviewed pull requests</h3>'
        '<div class="table-scroll">'
        '<table class="data-table">'
        "<thead><tr>"
        "<th>Repository</th><th>Pull request</th><th>Branch</th><th>Author</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody>'
        "</table>"
        "</div>"
        "</div>"
    )


def render_coverage_bar(requirements: list[dict[str, Any]]) -> str:
    total = len(requirements)
    if total == 0:
        return ""
    counts = {key: 0 for key in REQUIREMENT_STATUSES}
    for req in requirements:
        counts[req["status"]] += 1

    segments: list[str] = []
    legend: list[str] = []
    swatch_colors = {
        "met": "var(--status-pass-bar)",
        "partially_met": "var(--status-warn-bar)",
        "not_met": "var(--status-fail-bar)",
        "cannot_verify": "var(--status-neutral-bar)",
    }
    for key, (label, _) in REQUIREMENT_STATUSES.items():
        count = counts[key]
        if count > 0:
            pct = (count / total) * 100.0
            segments.append(
                f'<div class="coverage-seg coverage-seg--{key}" style="width: {pct:.2f}%" '
                f'title="{esc(label)}: {count} of {total}"></div>'
            )
        legend.append(
            '<li class="legend-item">'
            f'<span class="legend-swatch" style="background-color: {swatch_colors[key]}"></span>'
            f'<span>{esc(label)}: <strong>{count}</strong></span>'
            "</li>"
        )

    return (
        '<div class="coverage-bar-wrap">'
        f'<div class="coverage-track" role="img" aria-label="Requirements coverage breakdown">{"".join(segments)}</div>'
        f'<ul class="coverage-legend">{"".join(legend)}</ul>'
        "</div>"
    )


def render_requirements(requirements: list[dict[str, Any]]) -> str:
    if not requirements:
        return '<p class="empty-state">No ticket or specification requirements were recorded for this review.</p>'

    counts = {key: 0 for key in REQUIREMENT_STATUSES}
    rows: list[str] = []
    for req in requirements:
        status = req["status"]
        counts[status] += 1
        label, tone = REQUIREMENT_STATUSES[status]
        req_type = "Explicit" if req["explicit"] else "Implied"
        evidence_items = req["evidence"]
        if len(evidence_items) == 1:
            evidence_html = esc(evidence_items[0])
        else:
            evidence_html = (
                '<ul class="evidence-list">'
                + "".join(f"<li>{esc(item)}</li>" for item in evidence_items)
                + "</ul>"
            )
        rows.append(
            f'<tr data-req-status="{status}">'
            f'<td class="cell-id">{esc(req["id"])}</td>'
            f'<td class="cell-prose">{esc(req["requirement"])}</td>'
            f'<td class="cell-muted">{esc(req["source"])}</td>'
            f'<td class="cell-muted cell-nowrap">{req_type}</td>'
            f"<td>{render_status_cell(label, tone)}</td>"
            f'<td class="cell-prose">{evidence_html}</td>'
            "</tr>"
        )

    filter_options = [
        ("all", f"All ({len(requirements)})"),
        ("met", f'Met ({counts["met"]})'),
        ("partially_met", f'Partially met ({counts["partially_met"]})'),
        ("not_met", f'Not met ({counts["not_met"]})'),
        ("cannot_verify", f'Cannot verify ({counts["cannot_verify"]})'),
    ]
    radios: list[str] = []
    for idx, (value, text) in enumerate(filter_options):
        checked = " checked" if idx == 0 else ""
        opt_id = f"req-filter-{value}"
        radios.append(
            '<span class="segmented-option">'
            f'<input type="radio" name="req-filter" id="{opt_id}" value="{value}"{checked}>'
            f'<label for="{opt_id}">{esc(text)}</label>'
            "</span>"
        )

    return (
        '<div class="filter-toolbar">'
        f'<div class="segmented-group" role="radiogroup" aria-label="Filter requirements by status">{"".join(radios)}</div>'
        "</div>"
        '<div class="table-scroll">'
        '<table class="data-table">'
        "<thead><tr>"
        "<th>ID</th><th>Requirement</th><th>Source</th><th>Type</th><th>Status</th><th>Evidence or gap</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody>'
        "</table>"
        "</div>"
        '<p class="empty-state is-hidden" id="req-filter-empty">No requirements match the selected status filter.</p>'
    )


def format_location(location: dict[str, Any]) -> str:
    lines = f'{location["line"]}'
    if location["line_end"] and location["line_end"] != location["line"]:
        lines = f'{location["line"]}-{location["line_end"]}'
    return f'{location["file"]}:{lines}'


def location_url(pr_url: str | None, location: dict[str, Any]) -> str | None:
    if not pr_url:
        return None
    match = BITBUCKET_PR_URL_RE.fullmatch(pr_url.strip())
    if not match:
        return pr_url
    return f'{match.group(1)}/diff#L{quote(location["file"], safe="/")}T{location["line"]}'


def render_comment_panel(item: dict[str, Any], pr_refs: dict[str, dict[str, str | None]]) -> str:
    location = item["location"]
    pr = pr_refs.get(location["pr"])
    target = f'{location["pr"]} / {format_location(location)}'
    target_html = render_link(target, location_url(pr["url"] if pr else None, location), mono=True)
    finding_id = esc(item["id"])
    return (
        f'<div class="comment-panel" data-comment-panel="{finding_id}" data-decision="pending">'
        '<div class="comment-panel-head">'
        '<p class="finding-field-label">Review comment</p>'
        f'<span class="comment-target">Post on {target_html}</span>'
        f'<span class="status-cell status-cell--neutral comment-state" data-comment-state="{finding_id}">Pending</span>'
        "</div>"
        f'<label class="visually-hidden" for="comment-text-{finding_id}">Comment for {finding_id}</label>'
        f'<textarea class="comment-text" id="comment-text-{finding_id}" data-comment-text="{finding_id}" rows="4">'
        f'{esc(item["comment"])}</textarea>'
        '<div class="comment-actions">'
        f'<button type="button" class="action-button action-button--approve" data-action="approve" data-finding="{finding_id}">Approve</button>'
        f'<button type="button" class="action-button" data-action="skip" data-finding="{finding_id}">Skip</button>'
        f'<button type="button" class="action-button action-button--quiet" data-action="reset" data-finding="{finding_id}">Reset text</button>'
        f'<span class="comment-edited is-hidden" data-comment-edited="{finding_id}">Edited</span>'
        f'<a class="comment-link is-hidden" data-comment-link="{finding_id}" target="_blank" rel="noopener noreferrer">View posted comment</a>'
        f'<span class="comment-error is-hidden" data-comment-error="{finding_id}"></span>'
        "</div>"
        "</div>"
    )


def render_publish_panel(findings: list[dict[str, Any]]) -> str:
    if not findings:
        return '<p class="empty-state">No findings, so there are no review comments to publish.</p>'
    return (
        '<div class="publish-panel">'
        '<div class="publish-summary">'
        '<p class="publish-counts tabular" id="publish-counts"></p>'
        '<p class="cell-muted" id="publish-help-served">Approve the comments to post and edit their text if needed, '
        "then post them. Each comment is posted inline on its pull request, file and line, and is never posted twice.</p>"
        '<p class="cell-muted" id="publish-help-static">Posting to Bitbucket needs the review-report publish service '
        "(<code>scripts/publish_server.py</code>) running, and this report opened through the local file server rather than "
        "as a file. Until then, copy the publish request into Claude or download it as JSON.</p>"
        "</div>"
        '<ol class="publish-list" id="publish-list"></ol>'
        '<p class="empty-state" id="publish-empty">No comments approved yet. Use Approve on a finding to queue its comment.</p>'
        '<div class="publish-actions">'
        '<button type="button" class="action-button action-button--approve" id="approve-all">Approve all pending</button>'
        '<button type="button" class="action-button action-button--primary is-hidden" id="post-publish" disabled>Post to Bitbucket</button>'
        '<button type="button" class="action-button" id="copy-publish" disabled>Copy publish request</button>'
        '<button type="button" class="action-button" id="download-publish" disabled>Download JSON</button>'
        '<button type="button" class="action-button action-button--quiet" id="reset-decisions">Reset all decisions</button>'
        '<span class="publish-feedback" id="publish-feedback" role="status" aria-live="polite"></span>'
        "</div>"
        "</div>"
    )


def build_publish_data(review: dict[str, Any], publish_url: str | None, report_path: str | None) -> str:
    pr_refs = {pr_reference(pr): pr for pr in review["pull_requests"]}
    comments: list[dict[str, Any]] = []
    for item in review["findings"]:
        location = item["location"]
        pr = pr_refs.get(location["pr"])
        comments.append(
            {
                "finding_id": item["id"],
                "title": item["title"],
                "severity": item["severity"],
                "category": item["category"],
                "pull_request": {
                    "ref": location["pr"],
                    "repo": pr["repo"] if pr else None,
                    "id": pr["id"] if pr else None,
                    "url": pr["url"] if pr else None,
                },
                "file": location["file"],
                "line": location["line"],
                "line_end": location["line_end"],
                "body": item["comment"],
            }
        )
    ticket = review["ticket"]
    data = {
        "storage_key": f'review-report:{ticket["key"] if ticket else ""}:{review["title"]}:{review["reviewed_at"]}',
        "ticket": ticket["key"] if ticket else None,
        "review_title": review["title"],
        "reviewed_at": review["reviewed_at"],
        "publish_url": publish_url,
        "report_path": report_path,
        "comments": comments,
    }
    encoded = json.dumps(data, ensure_ascii=False)
    return encoded.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_findings(findings: list[dict[str, Any]], pr_refs: dict[str, dict[str, str | None]]) -> str:
    if not findings:
        return '<p class="empty-state">No confirmed issues or potential risks were identified.</p>'

    confirmed_count = sum(1 for item in findings if item["category"] == "confirmed_issue")
    risk_count = len(findings) - confirmed_count

    cat_options = [
        ("all", f"All ({len(findings)})"),
        ("confirmed_issue", f"Confirmed issues ({confirmed_count})"),
        ("potential_risk", f"Potential risks ({risk_count})"),
    ]
    radios: list[str] = []
    for idx, (value, text) in enumerate(cat_options):
        checked = " checked" if idx == 0 else ""
        opt_id = f"finding-cat-{value}"
        radios.append(
            '<span class="segmented-option">'
            f'<input type="radio" name="finding-category" id="{opt_id}" value="{value}"{checked}>'
            f'<label for="{opt_id}">{esc(text)}</label>'
            "</span>"
        )

    cards: list[str] = []
    for item in findings:
        sev = item["severity"]
        sev_label, sev_tone, _ = FINDING_SEVERITIES[sev]
        cat = item["category"]
        cat_label = FINDING_CATEGORIES[cat][0]
        affected_text = ", ".join(item["affected"])
        cards.append(
            f'<article class="finding-row finding-row--{sev}" '
            f'data-finding-severity="{sev}" data-finding-category="{cat}">'
            '<div class="finding-header">'
            '<div class="finding-title-group">'
            f"{render_status_cell(sev_label, sev_tone)}"
            f'<h3 class="finding-title">{esc(item["title"])}</h3>'
            "</div>"
            f'<span class="finding-kind">{esc(cat_label)}</span>'
            "</div>"
            f'<p class="finding-affected">{esc(item["id"])} / Affected: {esc(affected_text)}</p>'
            '<div class="finding-grid">'
            "<div>"
            '<p class="finding-field-label">Explanation</p>'
            f'<p class="finding-field-value">{esc(item["explanation"])}</p>'
            "</div>"
            "<div>"
            '<p class="finding-field-label">Evidence</p>'
            f'<div class="finding-field-value--mono">{esc(item["evidence"])}</div>'
            "</div>"
            "<div>"
            '<p class="finding-field-label">Recommended action</p>'
            f'<p class="finding-field-value">{esc(item["recommended_action"])}</p>'
            "</div>"
            "</div>"
            f"{render_comment_panel(item, pr_refs)}"
            "</article>"
        )

    return (
        '<div class="filter-toolbar">'
        f'<div class="segmented-group" role="radiogroup" aria-label="Filter findings by classification">{"".join(radios)}</div>'
        '<label>'
        '<select class="filter-select" id="finding-severity-filter" aria-label="Filter findings by severity">'
        '<option value="all">All severities</option>'
        '<option value="critical">Critical</option>'
        '<option value="high">High</option>'
        '<option value="medium">Medium</option>'
        '<option value="low">Low</option>'
        "</select>"
        "</label>"
        "</div>"
        f'<div class="findings-list">{"".join(cards)}</div>'
        '<p class="empty-state is-hidden" id="finding-filter-empty">No findings match the selected filters.</p>'
    )


def render_out_of_scope(items: list[dict[str, Any]]) -> str:
    if not items:
        return '<p class="empty-state">No out-of-scope changes were detected across the reviewed pull requests.</p>'

    rows: list[str] = []
    for item in items:
        risk_label, risk_tone = OOS_RISKS[item["risk"]]
        rec_label, rec_tone = OOS_RECOMMENDATIONS[item["recommendation"]]
        files_html = '<ul class="file-list">' + "".join(f"<li>{esc(f)}</li>" for f in item["files"]) + "</ul>"
        rows.append(
            "<tr>"
            f'<td><div class="cell-id">{esc(item["pr"])}</div>{files_html}</td>'
            f'<td class="cell-prose">{esc(item["description"])}</td>'
            f'<td class="cell-prose">{esc(item["reason"])}</td>'
            f"<td>{render_status_cell(risk_label, risk_tone)}</td>"
            f"<td>{render_status_cell(rec_label, rec_tone)}</td>"
            "</tr>"
        )
    return (
        '<div class="table-scroll">'
        '<table class="data-table">'
        "<thead><tr>"
        "<th>PR and files</th><th>Change</th><th>Why out of scope</th><th>Risk</th><th>Recommendation</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody>'
        "</table>"
        "</div>"
    )


def render_relationships(items: list[dict[str, str]]) -> str:
    if not items:
        return '<p class="empty-state">No cross-repository relationships or integration boundaries were reported.</p>'

    rows: list[str] = []
    for item in items:
        boundary_label = BOUNDARY_TYPES[item["boundary"]]
        status_label, status_tone = RELATIONSHIP_STATUSES[item["status"]]
        rows.append(
            "<tr>"
            "<td>"
            '<span class="rel-pair">'
            f'<span>{esc(item["from_pr"])}</span>'
            '<span class="rel-arrow" aria-hidden="true">-&gt;</span>'
            f'<span>{esc(item["to_pr"])}</span>'
            "</span>"
            "</td>"
            f'<td class="cell-muted cell-nowrap">{esc(boundary_label)}</td>'
            f"<td>{render_status_cell(status_label, status_tone)}</td>"
            f'<td class="cell-prose">{esc(item["description"])}</td>'
            "</tr>"
        )
    return (
        '<div class="table-scroll">'
        '<table class="data-table">'
        "<thead><tr>"
        "<th>Connection</th><th>Boundary</th><th>Status</th><th>Integration notes</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody>'
        "</table>"
        "</div>"
    )


def render_missing_changes(items: list[dict[str, str | None]]) -> str:
    if not items:
        return '<p class="empty-state">No missing changes identified.</p>'

    entries: list[str] = []
    for item in items:
        meta_parts: list[str] = []
        if item["repo"]:
            meta_parts.append(item["repo"])
        if item["related_requirement"]:
            meta_parts.append(f'Requirement {item["related_requirement"]}')
        meta_html = f'<p class="entry-meta">{esc(" / ".join(meta_parts))}</p>' if meta_parts else ""
        impact_html = (
            f'<p class="entry-followup"><strong>Impact:</strong> {esc(item["impact"])}</p>'
            if item["impact"]
            else ""
        )
        entries.append(
            '<li class="entry-item">'
            f"{meta_html}"
            f'<p class="entry-body">{esc(item["description"])}</p>'
            f"{impact_html}"
            "</li>"
        )
    return f'<ul class="entry-list">{"".join(entries)}</ul>'


def render_unverified_assumptions(items: list[dict[str, str]]) -> str:
    if not items:
        return '<p class="empty-state">No unverified assumptions or conflicting requirements noted.</p>'

    entries: list[str] = []
    for item in items:
        entries.append(
            '<li class="entry-item">'
            f'<p class="entry-body">{esc(item["assumption"])}</p>'
            f'<p class="entry-followup"><strong>To confirm:</strong> {esc(item["owner_question"])}</p>'
            "</li>"
        )
    return f'<ul class="entry-list">{"".join(entries)}</ul>'


def render_sources(items: list[dict[str, str | None]]) -> str:
    if not items:
        return '<p class="empty-state">No external ticket or documentation sources were recorded.</p>'

    rows: list[str] = []
    for item in items:
        source_type = SOURCE_TYPES[item["type"] or "other"]
        status_label, status_tone = SOURCE_STATUSES[item["status"] or "read"]
        display_label = f'{item["ref"]}: {item["title"]}' if item["ref"] else (item["title"] or "")
        ref_html = render_link(display_label, item["url"])
        note_html = esc(item["note"]) if item["note"] else '<span class="cell-muted">None</span>'
        rows.append(
            "<tr>"
            f'<td class="cell-muted cell-nowrap">{esc(source_type)}</td>'
            f"<td>{ref_html}</td>"
            f"<td>{render_status_cell(status_label, status_tone)}</td>"
            f'<td class="cell-prose">{note_html}</td>'
            "</tr>"
        )
    return (
        '<div class="table-scroll">'
        '<table class="data-table">'
        "<thead><tr>"
        "<th>Type</th><th>Source</th><th>Status</th><th>Notes</th>"
        "</tr></thead>"
        f'<tbody>{"".join(rows)}</tbody>'
        "</table>"
        "</div>"
    )


def summarize_metrics(review: dict[str, Any]) -> dict[str, Any]:
    reqs = review["requirements"]
    req_counts = {key: 0 for key in REQUIREMENT_STATUSES}
    for req in reqs:
        req_counts[req["status"]] += 1

    findings = review["findings"]
    confirmed = sum(1 for item in findings if item["category"] == "confirmed_issue")
    risks = len(findings) - confirmed
    sev_counts = {key: 0 for key in FINDING_SEVERITIES}
    for item in findings:
        sev_counts[item["severity"]] += 1

    unreadable = sum(1 for src in review["sources"] if src["status"] == "unreadable")
    return {
        "verdict": review["verdict"],
        "verdict_label": VERDICTS[review["verdict"]],
        "pull_requests": len(review["pull_requests"]),
        "requirements": {"total": len(reqs), **req_counts},
        "findings": {"total": len(findings), "confirmed_issues": confirmed, "potential_risks": risks, **sev_counts},
        "out_of_scope": len(review["out_of_scope"]),
        "relationships": len(review["relationships"]),
        "missing_changes": len(review["missing_changes"]),
        "unverified_assumptions": len(review["unverified_assumptions"]),
        "sources": {"total": len(review["sources"]), "unreadable": unreadable},
    }


def render_html(
    review: dict[str, Any],
    template_path: Path = TEMPLATE_PATH,
    publish_url: str | None = None,
    report_path: str | None = None,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    metrics = summarize_metrics(review)

    req_total = metrics["requirements"]["total"]
    req_met = metrics["requirements"]["met"]
    if req_total == 0:
        req_metric_value = "N/A"
        req_metric_class = ""
    else:
        req_metric_value = f"{req_met} / {req_total}"
        if req_met == req_total:
            req_metric_class = "metric-value--pass"
        elif metrics["requirements"]["not_met"] > 0:
            req_metric_class = "metric-value--fail"
        else:
            req_metric_class = "metric-value--warn"

    confirmed = metrics["findings"]["confirmed_issues"]
    risks = metrics["findings"]["potential_risks"]
    oos_count = metrics["out_of_scope"]

    pr_refs = {pr_reference(pr): pr for pr in review["pull_requests"]}
    ticket = review["ticket"]
    page_title = f'{ticket["key"]} | {review["title"]}' if ticket else review["title"]

    replacements = {
        "PAGE_TITLE": esc(page_title),
        "TITLE": esc(review["title"]),
        "META_LINE": render_meta_line(review),
        "VERDICT_CLASS": review["verdict"],
        "VERDICT_LABEL": esc(VERDICTS[review["verdict"]]),
        "SUMMARY": esc(review["summary"]),
        "METRIC_REQ_VALUE": esc(req_metric_value),
        "METRIC_REQ_CLASS": req_metric_class,
        "METRIC_ISSUES_VALUE": str(confirmed),
        "METRIC_ISSUES_CLASS": "metric-value--fail" if confirmed > 0 else "metric-value--pass",
        "METRIC_RISKS_VALUE": str(risks),
        "METRIC_RISKS_CLASS": "metric-value--warn" if risks > 0 else "",
        "METRIC_OOS_VALUE": str(oos_count),
        "METRIC_OOS_CLASS": "metric-value--warn" if oos_count > 0 else "",
        "PULL_REQUESTS_BLOCK": render_pull_requests(review["pull_requests"]),
        "REQ_COUNT_LABEL": f"{req_total} total" if req_total else "None recorded",
        "COVERAGE_BAR_BLOCK": render_coverage_bar(review["requirements"]),
        "REQUIREMENTS_BLOCK": render_requirements(review["requirements"]),
        "FINDING_COUNT_LABEL": f'{metrics["findings"]["total"]} total' if metrics["findings"]["total"] else "None",
        "FINDINGS_BLOCK": render_findings(review["findings"], pr_refs),
        "PUBLISH_COUNT_LABEL": f'{metrics["findings"]["total"]} drafted' if metrics["findings"]["total"] else "None",
        "PUBLISH_BLOCK": render_publish_panel(review["findings"]),
        "PUBLISH_DATA": build_publish_data(review, publish_url, report_path),
        "OOS_COUNT_LABEL": f"{oos_count} total" if oos_count else "None",
        "OUT_OF_SCOPE_BLOCK": render_out_of_scope(review["out_of_scope"]),
        "REL_COUNT_LABEL": f'{metrics["relationships"]} total' if metrics["relationships"] else "None",
        "RELATIONSHIPS_BLOCK": render_relationships(review["relationships"]),
        "MISSING_CHANGES_BLOCK": render_missing_changes(review["missing_changes"]),
        "UNVERIFIED_ASSUMPTIONS_BLOCK": render_unverified_assumptions(review["unverified_assumptions"]),
        "SOURCES_COUNT_LABEL": f'{metrics["sources"]["total"]} total' if metrics["sources"]["total"] else "None",
        "SOURCES_BLOCK": render_sources(review["sources"]),
        "REVIEWED_AT": esc(review["reviewed_at"]),
    }

    def substitute(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in replacements:
            raise RuntimeError(f"Template contains unknown placeholder: {{{{{key}}}}}")
        return replacements[key]

    return PLACEHOLDER_RE.sub(substitute, template)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Path to review JSON file, or '-' to read from stdin.")
    parser.add_argument("--output", type=Path, help="Destination path for the rendered HTML report.")
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate the input JSON and print metrics without writing HTML.",
    )
    parser.add_argument(
        "--template",
        type=Path,
        default=TEMPLATE_PATH,
        help="Optional path to an HTML template (defaults to assets/review_template.html).",
    )
    parser.add_argument(
        "--publish-url",
        default=DEFAULT_PUBLISH_URL,
        help=f"Base URL of the local publish service the report posts through (default {DEFAULT_PUBLISH_URL}; '' disables posting).",
    )
    args = parser.parse_args(argv)
    if not args.validate_only and args.output is None:
        parser.error("--output is required unless --validate-only is set")
    if args.publish_url:
        errors: list[str] = []
        args.publish_url = validate_url(args.publish_url, "--publish-url", errors)
        if errors:
            parser.error(errors[0])
        args.publish_url = args.publish_url.rstrip("/")
    else:
        args.publish_url = None
    return args


def load_input_json(input_arg: str) -> Any:
    if input_arg == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = Path(input_arg).read_text(encoding="utf-8")
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ValidationError(f"Invalid JSON input: {error.msg} (line {error.lineno}, column {error.colno})") from None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        raw = load_input_json(args.input)
        review = validate_review(raw)
        metrics = summarize_metrics(review)
        output_path: str | None = None
        if not args.validate_only:
            dest = args.output.expanduser().resolve()
            rendered = render_html(
                review,
                template_path=args.template,
                publish_url=args.publish_url,
                report_path=str(dest),
            )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(rendered, encoding="utf-8")
            output_path = str(dest)
        result = {
            "output": output_path,
            "validate_only": args.validate_only,
            **metrics,
        }
        print(json.dumps(result, indent=2))
    except (OSError, ValidationError, RuntimeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
