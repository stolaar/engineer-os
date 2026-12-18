"""Command-line interface for Engineer OS (`eos`)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engineer_os import __version__
from engineer_os.config import (
    VALID_TERMINALS,
    ConfigError,
    GlobalConfig,
    WorkspaceConfig,
    detect_local_timezone,
    load_global_config,
    load_workspace_config,
    save_global_config,
    save_workspace_config,
    with_paused,
)
from engineer_os.domain.models import (
    BlockerStatus,
    CommitmentStatus,
    ObjectiveRank,
    ObjectiveStatus,
    Priority,
    ProjectStatus,
    ResponsibilityStatus,
    RiskStatus,
    WaitingStatus,
    WorkflowRunStatus,
)
from engineer_os.domain.validation import DomainValidationError
from engineer_os.interaction.launcher import TerminalLauncher
from engineer_os.interaction.menu import CAPTURE_KINDS, DesktopMenu, DesktopMenuError, DesktopMenuProtocol
from engineer_os.interaction.notifications import LinuxDesktopNotifier, NotificationRequest, Notifier
from engineer_os.logging_utils import StructuredLogger
from engineer_os.paths import AppPaths, PathSecurityError, WorkspacePaths, validate_workspace_name, write_private_file
from engineer_os.runtime.base import RuntimeAdapter
from engineer_os.runtime.registry import detect_all_runtimes, get_runtime_adapter
from engineer_os.scheduling.clock import Clock, SystemClock
from engineer_os.scheduling.systemd import SchedulerError, SystemdUserScheduler
from engineer_os.storage.sqlite_store import StorageError, WorkspaceStore, serialize_dataclass
from engineer_os.workflows.accountability import AccountabilityService, ConsoleIO
from engineer_os.workflows.definition import WorkflowDefinitionError, discover_workflows
from engineer_os.workflows.runner import CheckpointTriggerRunner


REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass
class CLIContext:
    app_paths: AppPaths
    clock: Clock
    io: ConsoleIO
    json_output: bool
    workspace_override: str | None
    repo_root: Path
    notifier: Notifier
    launcher: TerminalLauncher
    scheduler: SystemdUserScheduler
    menu: DesktopMenuProtocol
    runtime_override: RuntimeAdapter | None = None


def _emit(ctx: CLIContext, payload: Any, text: str) -> None:
    if ctx.json_output:
        ctx.io.write_line(json.dumps(payload, indent=2, default=str))
    else:
        ctx.io.write_line(text)


def _resolve_workspace_name(ctx: CLIContext) -> str:
    if ctx.workspace_override:
        return validate_workspace_name(ctx.workspace_override)
    env_ws = os.environ.get("ENGINEER_OS_WORKSPACE")
    if env_ws:
        return validate_workspace_name(env_ws)
    return load_global_config(ctx.app_paths).default_workspace


def _open_workspace(ctx: CLIContext) -> tuple[WorkspacePaths, WorkspaceConfig, WorkspaceStore]:
    ws_name = _resolve_workspace_name(ctx)
    ws_paths = ctx.app_paths.workspace(ws_name)
    if not ws_paths.config_file.is_file():
        raise ConfigError(
            f"Workspace {ws_name!r} does not exist. Run `eos init` or `eos workspace create {ws_name}`."
        )
    config = load_workspace_config(ws_paths)
    store = WorkspaceStore(ws_paths.db_file, clock=ctx.clock)
    return ws_paths, config, store


def _init_workspace(
    ctx: CLIContext,
    name: str,
    *,
    provider: str,
    timezone_name: str | None,
    set_default: bool,
) -> tuple[WorkspacePaths, WorkspaceConfig]:
    safe_name = validate_workspace_name(name)
    ws_paths = ctx.app_paths.workspace(safe_name)
    if ws_paths.config_file.exists():
        raise ConfigError(f"Workspace {safe_name!r} already exists at {ws_paths.config_file}.")
    cfg = WorkspaceConfig.create_default(safe_name, provider=provider, timezone_name=timezone_name)
    save_workspace_config(ws_paths, cfg)
    WorkspaceStore(ws_paths.db_file, clock=ctx.clock)
    if set_default or not ctx.app_paths.global_config_file.exists():
        save_global_config(ctx.app_paths, GlobalConfig(default_workspace=safe_name))
    return ws_paths, cfg


# --- Command handlers ---


def _cmd_init(ctx: CLIContext, args: argparse.Namespace) -> int:
    ws_name = args.workspace_name or "work"
    ws_paths = ctx.app_paths.workspace(validate_workspace_name(ws_name))
    if ws_paths.config_file.exists() and not args.force:
        cfg = load_workspace_config(ws_paths)
        WorkspaceStore(ws_paths.db_file, clock=ctx.clock)
        if not ctx.app_paths.global_config_file.exists():
            save_global_config(ctx.app_paths, GlobalConfig(default_workspace=cfg.name))
        _emit(
            ctx,
            {"initialized": False, "already_exists": True, "workspace": cfg.name, "config": str(ws_paths.config_file)},
            f"Workspace {cfg.name!r} is already initialized at {ws_paths.config_file}.",
        )
        return 0

    tz = args.timezone or detect_local_timezone()
    cfg = WorkspaceConfig.create_default(ws_name, provider=args.provider, timezone_name=tz)
    save_workspace_config(ws_paths, cfg)
    WorkspaceStore(ws_paths.db_file, clock=ctx.clock)
    save_global_config(ctx.app_paths, GlobalConfig(default_workspace=cfg.name))
    _emit(
        ctx,
        {
            "initialized": True,
            "workspace": cfg.name,
            "timezone": cfg.schedule.timezone,
            "provider": cfg.agent.provider,
            "config_file": str(ws_paths.config_file),
            "data_dir": str(ws_paths.root_dir),
        },
        (
            f"Initialized Engineer OS workspace '{cfg.name}'.\n"
            f"  Config:   {ws_paths.config_file}\n"
            f"  Data dir: {ws_paths.root_dir}\n"
            f"  Timezone: {cfg.schedule.timezone}\n"
            f"  Provider: {cfg.agent.provider}"
        ),
    )
    return 0


def _cmd_workspace(ctx: CLIContext, args: argparse.Namespace) -> int:
    action = args.ws_action or "list"
    if action == "list":
        cfg_dir = ctx.app_paths.workspaces_config_dir
        names = sorted(p.stem for p in cfg_dir.glob("*.toml")) if cfg_dir.is_dir() else []
        current = None
        if ctx.app_paths.global_config_file.is_file():
            current = load_global_config(ctx.app_paths).default_workspace
        rows = [{"name": n, "active": n == current} for n in names]
        text = "\n".join(f"{'*' if r['active'] else ' '} {r['name']}" for r in rows) or "(no workspaces)"
        _emit(ctx, {"current": current, "workspaces": rows}, text)
        return 0

    if action == "create":
        ws_paths, cfg = _init_workspace(
            ctx,
            args.name,
            provider=args.provider,
            timezone_name=args.timezone,
            set_default=args.use,
        )
        _emit(
            ctx,
            {"created": cfg.name, "config_file": str(ws_paths.config_file)},
            f"Created workspace '{cfg.name}' ({ws_paths.config_file}).",
        )
        return 0

    if action == "use":
        safe = validate_workspace_name(args.name)
        ws_paths = ctx.app_paths.workspace(safe)
        if not ws_paths.config_file.is_file():
            raise ConfigError(f"Workspace {safe!r} does not exist.")
        save_global_config(ctx.app_paths, GlobalConfig(default_workspace=safe))
        _emit(ctx, {"default_workspace": safe}, f"Active workspace set to '{safe}'.")
        return 0

    if action == "export":
        ws_paths, cfg, store = _open_workspace(ctx)
        data = store.export_data()
        data["workspace"] = cfg.name
        if args.output:
            out_path = Path(args.output).expanduser().resolve()
            write_private_file(out_path, json.dumps(data, indent=2))
            _emit(ctx, {"exported_to": str(out_path)}, f"Exported workspace '{cfg.name}' to {out_path}.")
        else:
            ctx.io.write_line(json.dumps(data, indent=2))
        return 0

    if action == "backup":
        ws_paths, cfg, store = _open_workspace(ctx)
        stamp = ctx.clock.now_utc().strftime("%Y%m%dT%H%M%SZ")
        dest = (
            Path(args.output).expanduser().resolve()
            if args.output
            else ws_paths.backups_dir / f"{cfg.name}-{stamp}.db"
        )
        store.backup_to(dest)
        _emit(ctx, {"backup_file": str(dest)}, f"Backed up workspace '{cfg.name}' to {dest}.")
        return 0

    raise ConfigError(f"Unknown workspace action: {action}")


def _cmd_workflow(ctx: CLIContext, args: argparse.Namespace) -> int:
    action = args.wf_action or "list"
    workflows = discover_workflows(ctx.repo_root)
    enabled: tuple[str, ...] = ()
    if ctx.app_paths.global_config_file.is_file():
        _, cfg, _ = _open_workspace(ctx)
        enabled = cfg.enabled_workflows

    if action == "list":
        rows = [
            {
                "name": wf.name,
                "version": wf.version,
                "enabled": wf.name in enabled,
                "checkpoints": sorted(wf.checkpoints),
                "description": wf.description,
            }
            for wf in workflows
        ]
        lines = [
            f"{'[enabled]' if r['enabled'] else '[disabled]'} {r['name']} (v{r['version']}) — {r['description']}"
            for r in rows
        ]
        _emit(ctx, {"workflows": rows}, "\n".join(lines) or "(no workflows discovered)")
        return 0

    ws_paths, cfg, _ = _open_workspace(ctx)
    known = {wf.name for wf in workflows}
    if args.name not in known:
        raise WorkflowDefinitionError(f"Unknown workflow {args.name!r}. Available: {sorted(known)}")

    if action == "enable":
        new_enabled = tuple(dict.fromkeys((*cfg.enabled_workflows, args.name)))
        updated = WorkspaceConfig(
            name=cfg.name,
            agent=cfg.agent,
            schedule=cfg.schedule,
            checkpoints=cfg.checkpoints,
            notifications=cfg.notifications,
            accountability=cfg.accountability,
            privacy=cfg.privacy,
            enabled_workflows=new_enabled,
        )
        save_workspace_config(ws_paths, updated)
        _emit(ctx, {"workflow": args.name, "enabled": True}, f"Enabled workflow '{args.name}'.")
        return 0

    if action == "disable":
        new_enabled = tuple(w for w in cfg.enabled_workflows if w != args.name)
        updated = WorkspaceConfig(
            name=cfg.name,
            agent=cfg.agent,
            schedule=cfg.schedule,
            checkpoints=cfg.checkpoints,
            notifications=cfg.notifications,
            accountability=cfg.accountability,
            privacy=cfg.privacy,
            enabled_workflows=new_enabled,
        )
        save_workspace_config(ws_paths, updated)
        _emit(ctx, {"workflow": args.name, "enabled": False}, f"Disabled workflow '{args.name}'.")
        return 0

    raise ConfigError(f"Unknown workflow action: {action}")


def _cmd_today(ctx: CLIContext, args: argparse.Namespace) -> int:
    ws_paths, cfg, store = _open_workspace(ctx)
    svc = AccountabilityService(cfg, ws_paths, store, clock=ctx.clock)
    _emit(ctx, svc.snapshot_as_dict(), svc.format_today_summary())
    if getattr(args, "hold", False) and not ctx.json_output:
        try:
            ctx.io.read_line("\nPress Enter to close...")
        except EOFError:
            pass
    return 0


def _cmd_responsibilities(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, _, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        status = ResponsibilityStatus(args.status) if args.status else None
        items = store.list_responsibilities(status=status)
        lines = [
            f"[{r.id}] ({r.status.value}, {r.priority.value}) {r.title}"
            + (f" | next: {r.next_action}" if r.next_action else "")
            for r in items
        ]
        _emit(ctx, [serialize_dataclass(r) for r in items], "\n".join(lines) or "(no responsibilities)")
        return 0
    if action == "add":
        created = store.create_responsibility(
            args.title,
            description=args.description or "",
            priority=Priority(args.priority),
            next_action=args.next_action,
        )
        _emit(ctx, serialize_dataclass(created), f"Added responsibility [{created.id}]: {created.title}")
        return 0
    if action == "update":
        updated = store.update_responsibility(
            args.id,
            priority=Priority(args.priority) if args.priority else None,
            next_action=args.next_action,
            description=args.description,
            record_progress_now=args.progress,
        )
        _emit(ctx, serialize_dataclass(updated), f"Updated responsibility [{updated.id}].")
        return 0
    if action in ("complete", "archive", "pause", "activate"):
        target_map = {
            "complete": ResponsibilityStatus.COMPLETED,
            "archive": ResponsibilityStatus.ARCHIVED,
            "pause": ResponsibilityStatus.PAUSED,
            "activate": ResponsibilityStatus.ACTIVE,
        }
        updated = store.update_responsibility(args.id, status=target_map[action])
        _emit(ctx, serialize_dataclass(updated), f"Responsibility [{updated.id}] -> {updated.status.value}.")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_commitments(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, _, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        status = CommitmentStatus(args.status) if args.status else None
        items = store.list_commitments(status=status)
        lines = [
            f"[{c.id}] ({c.status.value}) to {c.stakeholder}: {c.title}"
            + (f" (due {c.due_date})" if c.due_date else "")
            for c in items
        ]
        _emit(ctx, [serialize_dataclass(c) for c in items], "\n".join(lines) or "(no commitments)")
        return 0
    if action == "add":
        created = store.create_commitment(
            args.title,
            args.stakeholder,
            description=args.description or "",
            priority=Priority(args.priority),
            due_date=args.due,
            follow_up_date=args.follow_up,
            responsibility_id=args.responsibility,
            project_id=args.project,
        )
        _emit(ctx, serialize_dataclass(created), f"Added commitment [{created.id}] to {created.stakeholder}.")
        return 0
    if action == "fulfill":
        updated = store.transition_commitment(args.id, CommitmentStatus.FULFILLED, note=args.note)
        _emit(ctx, serialize_dataclass(updated), f"Commitment [{updated.id}] fulfilled.")
        return 0
    if action == "cancel":
        updated = store.transition_commitment(args.id, CommitmentStatus.CANCELLED, note=args.note)
        _emit(ctx, serialize_dataclass(updated), f"Commitment [{updated.id}] cancelled.")
        return 0
    if action == "renegotiate":
        updated = store.transition_commitment(
            args.id, CommitmentStatus.RENEGOTIATED, due_date=args.due, note=args.note
        )
        _emit(ctx, serialize_dataclass(updated), f"Commitment [{updated.id}] renegotiated.")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_waiting(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, _, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        items = store.list_waiting_items(only_open=not args.all)
        lines = [
            f"[{w.id}] ({w.status.value}) on {w.owner} | follow-up {w.follow_up_date}: {w.title}"
            for w in items
        ]
        _emit(ctx, [serialize_dataclass(w) for w in items], "\n".join(lines) or "(no waiting items)")
        return 0
    if action == "add":
        created = store.create_waiting_item(
            args.title,
            args.owner,
            follow_up_date=args.follow_up,
            due_date=args.due,
            description=args.description or "",
            priority=Priority(args.priority),
            responsibility_id=args.responsibility,
            project_id=args.project,
        )
        _emit(
            ctx,
            serialize_dataclass(created),
            f"Added waiting item [{created.id}] (follow-up {created.follow_up_date}).",
        )
        return 0
    if action == "follow-up":
        updated = store.record_waiting_followup(args.id, next_follow_up_date=args.next_follow_up)
        _emit(
            ctx,
            serialize_dataclass(updated),
            f"Recorded follow-up for [{updated.id}]; next follow-up {updated.follow_up_date}.",
        )
        return 0
    if action == "resolve":
        updated = store.transition_waiting_item(args.id, WaitingStatus.RESOLVED)
        _emit(ctx, serialize_dataclass(updated), f"Waiting item [{updated.id}] resolved.")
        return 0
    if action == "cancel":
        updated = store.transition_waiting_item(args.id, WaitingStatus.CANCELLED)
        _emit(ctx, serialize_dataclass(updated), f"Waiting item [{updated.id}] cancelled.")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_objectives(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, cfg, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        target = args.date
        items = store.list_objectives(target_date=target)
        lines = [
            f"[{o.id}] ({o.target_date}, {o.rank.value}, {o.status.value}) {o.title}"
            for o in items
        ]
        _emit(ctx, [serialize_dataclass(o) for o in items], "\n".join(lines) or "(no objectives)")
        return 0
    if action == "add":
        target = args.date or ctx.clock.today_local(cfg.schedule.timezone).isoformat()
        created = store.create_objective(
            args.title,
            target,
            rank=ObjectiveRank(args.rank),
            first_action=args.first_action,
            responsibility_id=args.responsibility,
            project_id=args.project,
        )
        _emit(ctx, serialize_dataclass(created), f"Added {created.rank.value} objective [{created.id}].")
        return 0
    if action == "complete":
        updated = store.transition_objective(args.id, ObjectiveStatus.COMPLETED)
        _emit(ctx, serialize_dataclass(updated), f"Objective [{updated.id}] completed.")
        return 0
    if action == "drop":
        updated = store.transition_objective(args.id, ObjectiveStatus.DROPPED)
        _emit(ctx, serialize_dataclass(updated), f"Objective [{updated.id}] dropped.")
        return 0
    if action == "carry-forward":
        target = args.date or ctx.clock.today_local(cfg.schedule.timezone).isoformat()
        created = store.carry_forward_objective(args.id, target)
        _emit(ctx, serialize_dataclass(created), f"Carried forward [{args.id}] -> [{created.id}] ({target}).")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_blockers(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, _, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        items = store.list_blockers(only_open=not args.all)
        lines = [f"[{b.id}] ({b.status.value}, {b.priority.value}) {b.title}" for b in items]
        _emit(ctx, [serialize_dataclass(b) for b in items], "\n".join(lines) or "(no blockers)")
        return 0
    if action == "add":
        created = store.create_blocker(
            args.title,
            description=args.description or "",
            priority=Priority(args.priority),
            owner_or_escalation=args.escalation,
            responsibility_id=args.responsibility,
            project_id=args.project,
            objective_id=args.objective,
        )
        _emit(ctx, serialize_dataclass(created), f"Added blocker [{created.id}].")
        return 0
    if action == "escalate":
        updated = store.transition_blocker(args.id, BlockerStatus.ESCALATED, owner_or_escalation=args.escalation)
        _emit(ctx, serialize_dataclass(updated), f"Blocker [{updated.id}] escalated.")
        return 0
    if action == "resolve":
        updated = store.transition_blocker(args.id, BlockerStatus.RESOLVED)
        _emit(ctx, serialize_dataclass(updated), f"Blocker [{updated.id}] resolved.")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_risks(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, _, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        items = store.list_risks(only_open=not args.all)
        lines = [
            f"[{r.id}] ({r.status.value}, {r.priority.value}) {r.title}"
            + (f" | mitigation: {r.mitigation_action}" if r.mitigation_action else "")
            for r in items
        ]
        _emit(ctx, [serialize_dataclass(r) for r in items], "\n".join(lines) or "(no risks)")
        return 0
    if action == "add":
        created = store.create_risk(
            args.title,
            description=args.description or "",
            priority=Priority(args.priority),
            mitigation_action=args.mitigation,
            follow_up_date=args.follow_up,
            responsibility_id=args.responsibility,
            project_id=args.project,
        )
        _emit(ctx, serialize_dataclass(created), f"Added risk [{created.id}].")
        return 0
    if action == "mitigate":
        updated = store.update_risk(
            args.id,
            status=RiskStatus.MITIGATING,
            mitigation_action=args.mitigation,
            follow_up_date=args.follow_up,
        )
        _emit(ctx, serialize_dataclass(updated), f"Updated risk [{updated.id}] -> mitigating.")
        return 0
    if action == "close":
        updated = store.update_risk(args.id, status=RiskStatus.CLOSED)
        _emit(ctx, serialize_dataclass(updated), f"Risk [{updated.id}] closed.")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_projects(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, _, store = _open_workspace(ctx)
    action = args.subaction or "list"
    if action == "list":
        items = store.list_projects()
        lines = [
            f"[{p.id}] ({p.status.value}, {p.priority.value}) {p.title}"
            + (f" | next: {p.next_action}" if p.next_action else "")
            for p in items
        ]
        _emit(ctx, [serialize_dataclass(p) for p in items], "\n".join(lines) or "(no projects)")
        return 0
    if action == "add":
        created = store.create_project(
            args.title,
            description=args.description or "",
            priority=Priority(args.priority),
            responsibility_id=args.responsibility,
            acceptance_criteria=args.acceptance_criteria,
            next_action=args.next_action,
            due_date=args.due,
        )
        _emit(ctx, serialize_dataclass(created), f"Added project [{created.id}]: {created.title}")
        return 0
    if action == "update":
        updated = store.update_project(
            args.id,
            next_action=args.next_action,
            record_progress_now=args.progress,
            record_stakeholder_update_now=args.stakeholder_update,
        )
        _emit(ctx, serialize_dataclass(updated), f"Updated project [{updated.id}].")
        return 0
    if action == "complete":
        updated = store.update_project(args.id, status=ProjectStatus.COMPLETED)
        _emit(ctx, serialize_dataclass(updated), f"Project [{updated.id}] completed.")
        return 0
    raise ConfigError(f"Unknown action: {action}")


def _cmd_checkin(ctx: CLIContext, args: argparse.Namespace) -> int:
    ws_paths, cfg, store = _open_workspace(ctx)
    svc = AccountabilityService(cfg, ws_paths, store, clock=ctx.clock)
    runtime = None if args.no_ai else (ctx.runtime_override or get_runtime_adapter(cfg.agent.provider))
    run = svc.run_ai_checkin(
        args.checkpoint,
        runtime,
        ctx.io,
        interactive=args.interactive,
        user_note=args.note,
    )
    if ctx.json_output:
        ctx.io.write_line(json.dumps(serialize_dataclass(run), indent=2))
    return 0


def _maybe_hold(ctx: CLIContext, args: argparse.Namespace) -> None:
    if getattr(args, "hold", False) and not ctx.json_output:
        try:
            ctx.io.read_line("\nPress Enter to close...")
        except EOFError:
            pass


def _cmd_capture(ctx: CLIContext, args: argparse.Namespace) -> int:
    ws_paths, cfg, store = _open_workspace(ctx)
    svc = AccountabilityService(cfg, ws_paths, store, clock=ctx.clock)
    runtime = None if args.no_ai else (ctx.runtime_override or get_runtime_adapter(cfg.agent.provider))
    if runtime is not None:
        result = svc.capture_with_ai(
            args.text,
            runtime,
            io=ctx.io,
            fallback_kind=args.kind,
            stakeholder=args.stakeholder,
            owner=args.owner,
            due_date=args.due,
            follow_up_date=args.follow_up,
            priority=Priority(args.priority),
            auto_confirm=args.yes,
        )
        if not result["confirmed"]:
            _emit(ctx, result, "Capture cancelled; nothing persisted.")
            _maybe_hold(ctx, args)
            return 0
        if result.get("ai_used"):
            summary = ", ".join(f"{a['op']} [{a['id']}]" for a in result["applied"]) or "no operations applied"
            _emit(ctx, result, f"Confirmed capture: {summary}.")
            _maybe_hold(ctx, args)
            return 0
    else:
        result = svc.capture_deterministic(
            args.text,
            kind=args.kind,
            stakeholder=args.stakeholder,
            owner=args.owner,
            due_date=args.due,
            follow_up_date=args.follow_up,
            priority=Priority(args.priority),
            io=None if args.yes else ctx.io,
            auto_confirm=args.yes,
        )
        if not result["confirmed"]:
            _emit(ctx, result, "Capture cancelled; nothing persisted.")
            _maybe_hold(ctx, args)
            return 0
    _emit(ctx, result, f"Captured {result['kind']} [{result['created']['id']}].")
    _maybe_hold(ctx, args)
    return 0


def _cmd_status(ctx: CLIContext, _args: argparse.Namespace) -> int:
    ws_paths, cfg, store = _open_workspace(ctx)
    today_date = ctx.clock.today_local(cfg.schedule.timezone)
    snap = store.daily_snapshot(today_date, stale_days=cfg.accountability.stale_responsibility_days)
    runs = store.list_workflow_runs(scheduled_date=today_date.isoformat())
    ok, integrity = store.check_integrity()
    payload = {
        "workspace": cfg.name,
        "local_date": snap.local_date,
        "timezone": cfg.schedule.timezone,
        "paused_until": cfg.schedule.paused_until,
        "pause_reason": cfg.schedule.pause_reason,
        "enabled_workflows": list(cfg.enabled_workflows),
        "db_integrity": integrity,
        "counts": {
            "active_responsibilities": len(snap.active_responsibilities),
            "stale_responsibilities": len(snap.stale_responsibilities),
            "today_objectives": len(snap.today_objectives),
            "overdue_commitments": len(snap.overdue_commitments),
            "due_today_commitments": len(snap.due_today_commitments),
            "waiting_needing_followup": len(snap.waiting_needing_followup),
            "open_blockers": len(snap.open_blockers),
            "open_risks": len(snap.open_risks),
        },
        "today_runs": [serialize_dataclass(r) for r in runs],
    }
    text_lines = [
        f"Engineer OS Status (workspace: {cfg.name}, date: {snap.local_date}, tz: {cfg.schedule.timezone})",
        f"  Database integrity: {integrity} (schema v{store.schema_version()})",
        f"  Enabled workflows:  {', '.join(cfg.enabled_workflows) or '(none)'}",
        f"  Pause state:        {cfg.schedule.paused_until or 'active'}",
        f"  Responsibilities:   {len(snap.active_responsibilities)} active ({len(snap.stale_responsibilities)} stale)",
        f"  Commitments:        {len(snap.overdue_commitments)} overdue, {len(snap.due_today_commitments)} due today",
        f"  Waiting follow-ups: {len(snap.waiting_needing_followup)} due",
        f"  Open blockers/risks:{len(snap.open_blockers)} blockers, {len(snap.open_risks)} risks",
    ]
    _emit(ctx, payload, "\n".join(text_lines))
    return 0 if ok else 1


def _cmd_trigger(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, cfg, store = _open_workspace(ctx)
    logger = StructuredLogger(ctx.app_paths, clock=ctx.clock)
    runner = CheckpointTriggerRunner(
        cfg,
        store,
        ctx.notifier,
        ctx.launcher,
        clock=ctx.clock,
        logger=logger,
    )
    outcome = runner.trigger(
        args.checkpoint,
        dry_run=args.dry_run,
        allow_launch=not args.no_launch,
    )
    payload = {
        "checkpoint": args.checkpoint,
        "action": outcome.decision.action.value,
        "reason": outcome.decision.reason,
        "scheduled_date": outcome.decision.scheduled_date,
        "run": serialize_dataclass(outcome.run) if outcome.run else None,
        "notification": {
            "delivered": outcome.notification.delivered,
            "action_selected": outcome.notification.action_selected,
            "supports_actions": outcome.notification.supports_actions,
            "error": outcome.notification.error,
        }
        if outcome.notification
        else None,
        "launch": {
            "launched": outcome.launch.launched,
            "backend": outcome.launch.backend,
            "error": outcome.launch.error,
        }
        if outcome.launch
        else None,
    }
    text = f"[{outcome.decision.action.value}] {outcome.decision.reason}"
    if outcome.run:
        text += f" (run {outcome.run.id}: {outcome.run.status.value})"
    _emit(ctx, payload, text)
    return 0


def _cmd_pause(ctx: CLIContext, args: argparse.Namespace) -> int:
    ws_paths, cfg, _ = _open_workspace(ctx)
    until = args.until or "indefinite"
    updated = with_paused(cfg, paused_until=until, reason=args.reason)
    save_workspace_config(ws_paths, updated)
    _emit(
        ctx,
        {"workspace": updated.name, "paused_until": until, "reason": args.reason},
        f"Paused workspace '{updated.name}' ({until}).",
    )
    return 0


def _cmd_resume(ctx: CLIContext, _args: argparse.Namespace) -> int:
    ws_paths, cfg, _ = _open_workspace(ctx)
    updated = with_paused(cfg, paused_until=None, reason=None)
    save_workspace_config(ws_paths, updated)
    _emit(ctx, {"workspace": updated.name, "paused_until": None}, f"Resumed workspace '{updated.name}'.")
    return 0


def _cmd_schedule(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, cfg, _ = _open_workspace(ctx)
    action = args.sched_action or "status"
    if action == "preview":
        units = ctx.scheduler.preview(cfg)
        payload = [{"filename": u.filename, "content": u.content} for u in units]
        text = "\n".join(f"--- {u.filename} ---\n{u.content}" for u in units) or "(no enabled checkpoints)"
        _emit(ctx, {"units": payload}, text)
        return 0
    if action == "install":
        written = ctx.scheduler.install(cfg)
        _emit(
            ctx,
            {"installed": [str(p) for p in written]},
            "Installed systemd user units:\n" + "\n".join(f"  {p}" for p in written),
        )
        return 0
    if action == "remove":
        removed = ctx.scheduler.remove(cfg.name)
        _emit(
            ctx,
            {"removed": [str(p) for p in removed]},
            f"Removed {len(removed)} systemd unit file(s) for '{cfg.name}'.",
        )
        return 0
    if action == "status":
        info = ctx.scheduler.status(cfg.name)
        text = (
            f"Scheduler ({info['backend']}): available={info['available']} ({info['detail']})\n"
            f"  Unit dir: {info['unit_dir']}\n"
            f"  Installed timers: {', '.join(info['installed_timers']) or '(none)'}"
        )
        _emit(ctx, info, text)
        return 0
    raise ConfigError(f"Unknown schedule action: {action}")


def _cmd_runs(ctx: CLIContext, args: argparse.Namespace) -> int:
    _, cfg, store = _open_workspace(ctx)
    action = args.runs_action or "list"
    if action == "list":
        runs = store.list_workflow_runs(scheduled_date=args.date, limit=args.limit)
        lines = [
            f"[{r.id}] {r.scheduled_date} {r.checkpoint}: {r.status.value} (reminders={r.reminder_count})"
            for r in runs
        ]
        _emit(ctx, [serialize_dataclass(r) for r in runs], "\n".join(lines) or "(no workflow runs)")
        return 0
    if action == "skip":
        updated = store.update_workflow_run(args.id, status=WorkflowRunStatus.SKIPPED, actor="user")
        _emit(ctx, serialize_dataclass(updated), f"Workflow run [{updated.id}] marked skipped.")
        return 0
    if action == "snooze":
        from datetime import timedelta

        minutes = args.minutes or cfg.notifications.snooze_minutes
        until = (ctx.clock.now_utc() + timedelta(minutes=minutes)).isoformat()
        updated = store.update_workflow_run(
            args.id, status=WorkflowRunStatus.SNOOZED, snooze_until=until, actor="user"
        )
        _emit(ctx, serialize_dataclass(updated), f"Workflow run [{updated.id}] snoozed until {until}.")
        return 0
    raise ConfigError(f"Unknown runs action: {action}")


def _cmd_doctor(ctx: CLIContext, args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []
    checks.append({"check": "python", "ok": sys.version_info >= (3, 11), "detail": sys.version.split()[0]})

    initialized = ctx.app_paths.global_config_file.is_file()
    checks.append(
        {
            "check": "initialized",
            "ok": initialized,
            "detail": str(ctx.app_paths.global_config_file) if initialized else "Run `eos init`",
        }
    )

    if initialized:
        try:
            ws_paths, cfg, store = _open_workspace(ctx)
            ok, msg = store.check_integrity()
            checks.append({"check": "workspace_db", "ok": ok, "detail": f"{ws_paths.db_file} ({msg})"})
            checks.append(
                {
                    "check": "workspace_config",
                    "ok": True,
                    "detail": f"{cfg.name} (tz={cfg.schedule.timezone}, provider={cfg.agent.provider})",
                }
            )
            term_pref = cfg.notifications.terminal
        except (ConfigError, StorageError, PathSecurityError) as exc:
            checks.append({"check": "workspace", "ok": False, "detail": str(exc)})
            term_pref = "auto"
    else:
        term_pref = "auto"

    sched_ok, sched_detail = ctx.scheduler.is_available()
    checks.append({"check": "systemd_user", "ok": True, "available": sched_ok, "detail": sched_detail})

    notif_caps = ctx.notifier.capabilities()
    notif_detail = (
        f"backend={notif_caps['backend']}, available={notif_caps['available']}, actions={notif_caps['supports_actions']}"
        + ("" if notif_caps["supports_actions"] else " (fallback: plain notification + CLI hint)")
    )
    checks.append({"check": "notifications", "ok": True, **notif_caps, "detail": notif_detail})

    if getattr(args, "test_notification", False):
        test_res = ctx.notifier.send(
            NotificationRequest(
                title="Engineer OS — Test notification",
                body="Invoke Start, Snooze, or Skip to verify interactive notification actions.",
                fallback_command="eos doctor",
            )
        )
        test_detail = (
            f"delivered={test_res.delivered}, backend={test_res.backend}, "
            f"action={test_res.action_selected or 'none'}"
            + (f" ({test_res.error})" if test_res.error else "")
        )
        checks.append(
            {
                "check": "notification_test",
                "ok": test_res.delivered,
                "delivered": test_res.delivered,
                "backend": test_res.backend,
                "supports_actions": test_res.supports_actions,
                "action_selected": test_res.action_selected,
                "error": test_res.error,
                "detail": test_detail,
            }
        )

    menu_backend = ctx.menu.detect_backend()
    checks.append(
        {
            "check": "desktop_menu",
            "ok": True,
            "backend": menu_backend,
            "detail": menu_backend or "none detected (install rofi or zenity for `eos menu`)",
        }
    )

    term_backend = ctx.launcher.detect_backend(term_pref)
    checks.append(
        {
            "check": "terminal_launcher",
            "ok": True,
            "backend": term_backend,
            "detail": term_backend or "none detected",
        }
    )

    runtimes = [ctx.runtime_override.detect()] if ctx.runtime_override else detect_all_runtimes()
    for rt in runtimes:
        checks.append(
            {
                "check": f"runtime:{rt.name}",
                "ok": True,
                "available": rt.available,
                "experimental": rt.capabilities.experimental,
                "detail": rt.detail,
            }
        )

    all_ok = all(item["ok"] for item in checks)
    lines = [f"[{'OK' if item['ok'] else 'WARN'}] {item['check']}: {item['detail']}" for item in checks]
    lines.append(
        "Privacy note: Local state is stored under XDG directories outside the repo; "
        "when an external AI CLI provider is used, assembled checkpoint context is sent to that provider."
    )
    _emit(ctx, {"ok": all_ok, "checks": checks}, "\n".join(lines))
    return 0 if all_ok else 1


def _notify_info(ctx: CLIContext, title: str, body: str) -> None:
    ctx.notifier.send(NotificationRequest(title=title, body=body, actions=()))


def _cmd_menu(ctx: CLIContext, args: argparse.Namespace) -> int:
    ws_paths, cfg, store = _open_workspace(ctx)
    menu = ctx.menu
    if args.backend != "auto" and isinstance(menu, DesktopMenu):
        menu = DesktopMenu(preference=args.backend, runner=menu.runner, which_fn=menu._which)

    is_paused = bool(cfg.schedule.paused_until)
    pause_label = "Resume notifications" if is_paused else "Pause notifications"
    menu_entries: list[tuple[str, str]] = [
        ("Quick capture", "capture"),
        ("Check-in: morning", "morning"),
        ("Check-in: midday", "midday"),
        ("Check-in: shutdown", "shutdown"),
        ("Today's summary", "today"),
        (pause_label, "toggle-pause"),
    ]

    action = args.action
    if action is None:
        choice = menu.pick(f"Engineer OS ({cfg.name})", [label for label, _ in menu_entries])
        if not choice:
            _emit(ctx, {"cancelled": True}, "Menu cancelled.")
            return 0
        action = dict(menu_entries)[choice]

    terminal_pref = args.terminal or cfg.notifications.terminal

    if action == "capture":
        text = menu.prompt_text(f"Capture ({cfg.name})")
        if not text:
            _emit(ctx, {"action": "capture", "cancelled": True}, "Capture cancelled.")
            return 0
        if args.no_ai or cfg.agent.provider == "none":
            kind = args.kind or menu.pick("Capture kind", CAPTURE_KINDS)
            if not kind:
                _emit(ctx, {"action": "capture", "cancelled": True}, "Capture cancelled.")
                return 0
            svc = AccountabilityService(cfg, ws_paths, store, clock=ctx.clock)
            result = svc.capture_deterministic(text, kind=kind, auto_confirm=True)
            created_id = result["created"]["id"]
            msg = f"Captured {result['kind']} [{created_id}]: {text}"
            if cfg.notifications.enabled:
                _notify_info(ctx, f"Engineer OS — Captured {result['kind']}", f"[{created_id}] {text}")
            _emit(ctx, {"action": "capture", "result": result}, msg)
            return 0
        capture_args = ["capture", "--hold"]
        if args.kind:
            capture_args.extend(["--kind", args.kind])
        capture_args.append(text)
        launch = ctx.launcher.launch_eos_command(
            capture_args,
            cfg.name,
            window_name="eos-capture",
            preference=terminal_pref,
            tmux_session=cfg.notifications.tmux_session,
        )
        payload = {
            "action": "capture",
            "launched": launch.launched,
            "backend": launch.backend,
            "error": launch.error,
        }
        _emit(
            ctx,
            payload,
            f"Launched AI capture via {launch.backend}." if launch.launched else f"Launch failed: {launch.error}",
        )
        return 0 if launch.launched else 1

    if action in ("morning", "midday", "shutdown"):
        launch = ctx.launcher.launch_checkin(
            action,
            cfg.name,
            preference=terminal_pref,
            tmux_session=cfg.notifications.tmux_session,
        )
        payload = {
            "action": action,
            "launched": launch.launched,
            "backend": launch.backend,
            "error": launch.error,
        }
        _emit(
            ctx,
            payload,
            f"Launched {action} check-in via {launch.backend}." if launch.launched else f"Launch failed: {launch.error}",
        )
        return 0 if launch.launched else 1

    if action == "today":
        launch = ctx.launcher.launch_eos_command(
            ["today", "--hold"],
            cfg.name,
            window_name="eos-today",
            preference=terminal_pref,
            tmux_session=cfg.notifications.tmux_session,
        )
        payload = {
            "action": "today",
            "launched": launch.launched,
            "backend": launch.backend,
            "error": launch.error,
        }
        _emit(
            ctx,
            payload,
            f"Opened today's summary via {launch.backend}." if launch.launched else f"Launch failed: {launch.error}",
        )
        return 0 if launch.launched else 1

    if action == "toggle-pause":
        if is_paused:
            updated = with_paused(cfg, paused_until=None, reason=None)
            save_workspace_config(ws_paths, updated)
            msg = f"Resumed workspace '{updated.name}'."
            if cfg.notifications.enabled:
                _notify_info(ctx, "Engineer OS", msg)
            _emit(ctx, {"action": "toggle-pause", "paused_until": None}, msg)
        else:
            updated = with_paused(cfg, paused_until="indefinite", reason="Paused via desktop menu")
            save_workspace_config(ws_paths, updated)
            msg = f"Paused workspace '{updated.name}' (indefinite)."
            if cfg.notifications.enabled:
                _notify_info(ctx, "Engineer OS", msg)
            _emit(ctx, {"action": "toggle-pause", "paused_until": "indefinite"}, msg)
        return 0

    raise ConfigError(f"Unknown menu action: {action}")


def _cmd_web(ctx: CLIContext, args: argparse.Namespace) -> int:
    import webbrowser

    from engineer_os.web.server import create_dashboard_server

    _, cfg, _ = _open_workspace(ctx)
    server = create_dashboard_server(
        ctx.app_paths,
        cfg.name,
        host=args.host,
        port=args.port,
        clock=ctx.clock,
    )
    bound_host, bound_port = server.server_address[:2]
    url = f"http://{bound_host}:{bound_port}/"
    _emit(
        ctx,
        {"url": url, "workspace": cfg.name, "host": bound_host, "port": bound_port},
        f"Engineer OS Web Dashboard running at {url} (workspace: {cfg.name})\nPress Ctrl+C to stop.",
    )
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# --- Parser builder ---


def _make_common_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", default=argparse.SUPPRESS, help="Target workspace name (overrides default).")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output.")
    common.add_argument("--config-home", type=Path, default=argparse.SUPPRESS, help="Override XDG_CONFIG_HOME.")
    common.add_argument("--data-home", type=Path, default=argparse.SUPPRESS, help="Override XDG_DATA_HOME.")
    common.add_argument("--state-home", type=Path, default=argparse.SUPPRESS, help="Override XDG_STATE_HOME.")
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _make_common_parser()
    parser = argparse.ArgumentParser(
        prog="eos",
        description="Engineer OS — local-first, agent-agnostic engineering accountability & workflows.",
    )
    parser.add_argument("--version", action="version", version=f"eos {__version__}")
    parser.add_argument("--workspace", default=None, help="Target workspace name (overrides default).")
    parser.add_argument("--json", action="store_true", default=False, help="Emit machine-readable JSON output.")
    parser.add_argument("--config-home", type=Path, default=None, help="Override XDG_CONFIG_HOME.")
    parser.add_argument("--data-home", type=Path, default=None, help="Override XDG_DATA_HOME.")
    parser.add_argument("--state-home", type=Path, default=None, help="Override XDG_STATE_HOME.")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", parents=[common], help="Initialize Engineer OS and create the default workspace.")
    p_init.add_argument("--workspace-name", default="work", help="Initial workspace name (default: work).")
    p_init.add_argument("--provider", choices=("codex", "claude", "antigravity", "none"), default="antigravity")
    p_init.add_argument("--timezone", help="IANA timezone (defaults to system timezone).")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing workspace config.")

    # workspace
    p_ws = sub.add_parser("workspace", parents=[common], help="Manage isolated workspaces.")
    ws_sub = p_ws.add_subparsers(dest="ws_action")
    ws_sub.add_parser("list", parents=[common], help="List available workspaces.")
    p_ws_create = ws_sub.add_parser("create", parents=[common], help="Create a new isolated workspace.")
    p_ws_create.add_argument("name")
    p_ws_create.add_argument("--provider", choices=("codex", "claude", "antigravity", "none"), default="antigravity")
    p_ws_create.add_argument("--timezone")
    p_ws_create.add_argument("--use", action="store_true", help="Set as active default workspace.")
    p_ws_use = ws_sub.add_parser("use", parents=[common], help="Switch the default workspace.")
    p_ws_use.add_argument("name")
    p_ws_exp = ws_sub.add_parser("export", parents=[common], help="Export workspace data as JSON.")
    p_ws_exp.add_argument("-o", "--output", help="Write export JSON to file.")
    p_ws_bak = ws_sub.add_parser("backup", parents=[common], help="Create a consistent SQLite backup.")
    p_ws_bak.add_argument("-o", "--output", help="Backup file destination.")

    # workflow
    p_wf = sub.add_parser("workflow", parents=[common], help="Discover and toggle workflows.")
    wf_sub = p_wf.add_subparsers(dest="wf_action")
    wf_sub.add_parser("list", parents=[common], help="List available workflows.")
    p_wf_en = wf_sub.add_parser("enable", parents=[common], help="Enable a workflow in the active workspace.")
    p_wf_en.add_argument("name")
    p_wf_dis = wf_sub.add_parser("disable", parents=[common], help="Disable a workflow in the active workspace.")
    p_wf_dis.add_argument("name")

    # today
    p_today = sub.add_parser("today", parents=[common], help="Show deterministic accountability snapshot for today.")
    p_today.add_argument("--hold", action="store_true", help="Wait for Enter before exiting (useful in terminal popups).")

    # responsibilities
    p_resp = sub.add_parser("responsibilities", parents=[common], help="Manage ongoing responsibilities.")
    r_sub = p_resp.add_subparsers(dest="subaction")
    p_rl = r_sub.add_parser("list", parents=[common])
    p_rl.add_argument("--status", choices=[s.value for s in ResponsibilityStatus])
    p_ra = r_sub.add_parser("add", parents=[common])
    p_ra.add_argument("title")
    p_ra.add_argument("--description")
    p_ra.add_argument("--priority", choices=[p.value for p in Priority], default="medium")
    p_ra.add_argument("--next-action")
    p_ru = r_sub.add_parser("update", parents=[common])
    p_ru.add_argument("id")
    p_ru.add_argument("--priority", choices=[p.value for p in Priority])
    p_ru.add_argument("--next-action")
    p_ru.add_argument("--description")
    p_ru.add_argument("--progress", action="store_true", help="Record meaningful progress timestamp now.")
    for act in ("complete", "archive", "pause", "activate"):
        p_act = r_sub.add_parser(act, parents=[common])
        p_act.add_argument("id")
    p_resp.set_defaults(status=None)

    # commitments
    p_comm = sub.add_parser("commitments", parents=[common], help="Manage explicit commitments to stakeholders.")
    c_sub = p_comm.add_subparsers(dest="subaction")
    p_cl = c_sub.add_parser("list", parents=[common])
    p_cl.add_argument("--status", choices=[s.value for s in CommitmentStatus])
    p_ca = c_sub.add_parser("add", parents=[common])
    p_ca.add_argument("title")
    p_ca.add_argument("--stakeholder", required=True)
    p_ca.add_argument("--due", help="Due date YYYY-MM-DD.")
    p_ca.add_argument("--follow-up", help="Follow-up date YYYY-MM-DD.")
    p_ca.add_argument("--description")
    p_ca.add_argument("--priority", choices=[p.value for p in Priority], default="medium")
    p_ca.add_argument("--responsibility")
    p_ca.add_argument("--project")
    for act in ("fulfill", "cancel"):
        p_cact = c_sub.add_parser(act, parents=[common])
        p_cact.add_argument("id")
        p_cact.add_argument("--note")
    p_cren = c_sub.add_parser("renegotiate", parents=[common])
    p_cren.add_argument("id")
    p_cren.add_argument("--due", help="New due date YYYY-MM-DD.")
    p_cren.add_argument("--note")
    p_comm.set_defaults(status=None)

    # waiting
    p_wait = sub.add_parser("waiting", parents=[common], help="Manage waiting items and follow-ups.")
    w_sub = p_wait.add_subparsers(dest="subaction")
    p_wl = w_sub.add_parser("list", parents=[common])
    p_wl.add_argument("--all", action="store_true", help="Include resolved and cancelled items.")
    p_wa = w_sub.add_parser("add", parents=[common])
    p_wa.add_argument("title")
    p_wa.add_argument("--owner", required=True, help="Person or team you are waiting on.")
    p_wa.add_argument("--follow-up", help="Follow-up date YYYY-MM-DD (default: +2 days).")
    p_wa.add_argument("--due", help="Due date YYYY-MM-DD.")
    p_wa.add_argument("--description")
    p_wa.add_argument("--priority", choices=[p.value for p in Priority], default="medium")
    p_wa.add_argument("--responsibility")
    p_wa.add_argument("--project")
    p_wfu = w_sub.add_parser("follow-up", parents=[common])
    p_wfu.add_argument("id")
    p_wfu.add_argument("--next-follow-up", help="Next follow-up date YYYY-MM-DD.")
    for act in ("resolve", "cancel"):
        p_wact = w_sub.add_parser(act, parents=[common])
        p_wact.add_argument("id")
    p_wait.set_defaults(all=False)

    # objectives
    p_obj = sub.add_parser("objectives", parents=[common], help="Manage daily objectives.")
    o_sub = p_obj.add_subparsers(dest="subaction")
    p_ol = o_sub.add_parser("list", parents=[common])
    p_ol.add_argument("--date", help="Filter by YYYY-MM-DD.")
    p_oa = o_sub.add_parser("add", parents=[common])
    p_oa.add_argument("title")
    p_oa.add_argument("--date", help="Target date YYYY-MM-DD (default: today).")
    p_oa.add_argument("--rank", choices=[r.value for r in ObjectiveRank], default="primary")
    p_oa.add_argument("--first-action")
    p_oa.add_argument("--responsibility")
    p_oa.add_argument("--project")
    for act in ("complete", "drop"):
        p_oact = o_sub.add_parser(act, parents=[common])
        p_oact.add_argument("id")
    p_ocf = o_sub.add_parser("carry-forward", parents=[common])
    p_ocf.add_argument("id")
    p_ocf.add_argument("--date", help="New target date YYYY-MM-DD (default: today).")
    p_obj.set_defaults(date=None)

    # blockers
    p_blk = sub.add_parser("blockers", parents=[common], help="Manage active blockers.")
    b_sub = p_blk.add_subparsers(dest="subaction")
    p_bl = b_sub.add_parser("list", parents=[common])
    p_bl.add_argument("--all", action="store_true")
    p_ba = b_sub.add_parser("add", parents=[common])
    p_ba.add_argument("title")
    p_ba.add_argument("--description")
    p_ba.add_argument("--priority", choices=[p.value for p in Priority], default="high")
    p_ba.add_argument("--escalation")
    p_ba.add_argument("--responsibility")
    p_ba.add_argument("--project")
    p_ba.add_argument("--objective")
    p_be = b_sub.add_parser("escalate", parents=[common])
    p_be.add_argument("id")
    p_be.add_argument("--escalation")
    p_br = b_sub.add_parser("resolve", parents=[common])
    p_br.add_argument("id")
    p_blk.set_defaults(all=False)

    # risks
    p_risk = sub.add_parser("risks", parents=[common], help="Manage risks and mitigations.")
    rk_sub = p_risk.add_subparsers(dest="subaction")
    p_rkl = rk_sub.add_parser("list", parents=[common])
    p_rkl.add_argument("--all", action="store_true")
    p_rka = rk_sub.add_parser("add", parents=[common])
    p_rka.add_argument("title")
    p_rka.add_argument("--description")
    p_rka.add_argument("--priority", choices=[p.value for p in Priority], default="medium")
    p_rka.add_argument("--mitigation")
    p_rka.add_argument("--follow-up")
    p_rka.add_argument("--responsibility")
    p_rka.add_argument("--project")
    p_rkm = rk_sub.add_parser("mitigate", parents=[common])
    p_rkm.add_argument("id")
    p_rkm.add_argument("--mitigation", required=True)
    p_rkm.add_argument("--follow-up")
    p_rkc = rk_sub.add_parser("close", parents=[common])
    p_rkc.add_argument("id")
    p_risk.set_defaults(all=False)

    # projects
    p_proj = sub.add_parser("projects", parents=[common], help="Manage long-running projects.")
    pr_sub = p_proj.add_subparsers(dest="subaction")
    pr_sub.add_parser("list", parents=[common])
    p_pra = pr_sub.add_parser("add", parents=[common])
    p_pra.add_argument("title")
    p_pra.add_argument("--description")
    p_pra.add_argument("--priority", choices=[p.value for p in Priority], default="medium")
    p_pra.add_argument("--responsibility")
    p_pra.add_argument("--acceptance-criteria")
    p_pra.add_argument("--next-action")
    p_pra.add_argument("--due")
    p_pru = pr_sub.add_parser("update", parents=[common])
    p_pru.add_argument("id")
    p_pru.add_argument("--next-action")
    p_pru.add_argument("--progress", action="store_true")
    p_pru.add_argument("--stakeholder-update", action="store_true")
    p_prc = pr_sub.add_parser("complete", parents=[common])
    p_prc.add_argument("id")

    # checkin
    p_chk = sub.add_parser("checkin", parents=[common], help="Run an accountability checkpoint.")
    p_chk.add_argument("checkpoint", choices=("morning", "midday", "shutdown"))
    p_chk.add_argument("--no-ai", action="store_true", help="Force deterministic check-in without AI.")
    p_chk.add_argument("--interactive", action="store_true", help="Open interactive session with the configured AI CLI.")
    p_chk.add_argument("--note", help="Optional context note for this check-in.")

    # capture
    p_cap = sub.add_parser("capture", parents=[common], help="Capture a quick note, commitment, waiting item, or blocker.")
    p_cap.add_argument("text")
    p_cap.add_argument(
        "--kind",
        choices=("activity", "commitment", "waiting", "responsibility", "blocker", "risk", "objective"),
        default="activity",
    )
    p_cap.add_argument("--stakeholder")
    p_cap.add_argument("--owner")
    p_cap.add_argument("--due")
    p_cap.add_argument("--follow-up")
    p_cap.add_argument("--priority", choices=[p.value for p in Priority], default="medium")
    p_cap.add_argument("--no-ai", action="store_true", help="Force deterministic capture without AI.")
    p_cap.add_argument("-y", "--yes", action="store_true", help="Confirm without prompting.")
    p_cap.add_argument("--hold", action="store_true", help="Wait for Enter before exiting (useful in terminal popups).")

    # trigger, pause, resume, schedule, runs
    p_trig = sub.add_parser("trigger", parents=[common], help="Evaluate and trigger a scheduled checkpoint.")
    p_trig.add_argument("checkpoint", choices=("morning", "midday", "shutdown", "weekly"))
    p_trig.add_argument("--dry-run", action="store_true", help="Evaluate schedule without sending notifications or persisting.")
    p_trig.add_argument("--no-launch", action="store_true", help="Do not launch a terminal even if 'Start' is selected.")

    p_pause = sub.add_parser("pause", parents=[common], help="Pause scheduled checkpoint notifications.")
    p_pause.add_argument("--until", help="Resume date YYYY-MM-DD (or omit for indefinite pause).")
    p_pause.add_argument("--reason", help="Optional reason (e.g. vacation).")

    sub.add_parser("resume", parents=[common], help="Resume scheduled checkpoint notifications.")

    p_sched = sub.add_parser("schedule", parents=[common], help="Manage systemd user timers for checkpoints.")
    sched_sub = p_sched.add_subparsers(dest="sched_action")
    sched_sub.add_parser("preview", parents=[common], help="Print generated systemd unit files.")
    sched_sub.add_parser("install", parents=[common], help="Install and enable systemd user timers.")
    sched_sub.add_parser("remove", parents=[common], help="Disable and remove systemd user timers.")
    sched_sub.add_parser("status", parents=[common], help="Inspect systemd user timer status.")

    p_runs = sub.add_parser("runs", parents=[common], help="Inspect or adjust workflow checkpoint runs.")
    runs_sub = p_runs.add_subparsers(dest="runs_action")
    p_runs_list = runs_sub.add_parser("list", parents=[common])
    p_runs_list.add_argument("--date", help="Filter by scheduled_date YYYY-MM-DD.")
    p_runs_list.add_argument("--limit", type=int, default=20)
    p_runs_skip = runs_sub.add_parser("skip", parents=[common])
    p_runs_skip.add_argument("id")
    p_runs_snooze = runs_sub.add_parser("snooze", parents=[common])
    p_runs_snooze.add_argument("id")
    p_runs_snooze.add_argument("--minutes", type=int)
    p_runs.set_defaults(date=None, limit=20)

    # status, doctor, menu
    sub.add_parser("status", parents=[common], help="Show workspace health, pause state, and today's summary counts.")
    p_doc = sub.add_parser("doctor", parents=[common], help="Verify environment, persistence, scheduling, and runtime health.")
    p_doc.add_argument(
        "--test-notification",
        action="store_true",
        help="Send an interactive test notification using the active notifier backend.",
    )
    p_menu = sub.add_parser(
        "menu",
        parents=[common],
        help="Open a rofi/zenity desktop menu for quick capture, check-ins, and pause toggles.",
    )
    p_menu.add_argument(
        "--action",
        choices=("capture", "morning", "midday", "shutdown", "today", "toggle-pause"),
        help="Jump directly to a single menu action (useful for dedicated hotkeys).",
    )
    p_menu.add_argument(
        "--kind",
        choices=CAPTURE_KINDS,
        help="Skip the kind picker when using `--action capture`.",
    )
    p_menu.add_argument(
        "--backend",
        choices=("auto", "rofi", "zenity"),
        default="auto",
        help="Desktop prompt backend (default: auto-detect rofi then zenity).",
    )
    p_menu.add_argument(
        "--terminal",
        choices=VALID_TERMINALS,
        help="Override terminal emulator for launched sessions (e.g. kitty, alacritty, tmux).",
    )
    p_menu.add_argument(
        "--no-ai",
        action="store_true",
        help="Use deterministic rofi-only capture without opening an AI confirmation terminal.",
    )

    # web
    p_web = sub.add_parser(
        "web",
        parents=[common],
        help="Start the local-only web dashboard for graph & movement exploration.",
    )
    p_web.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    p_web.add_argument("--port", type=int, default=8765, help="Port to bind (default: 8765).")
    p_web.add_argument("--no-open", action="store_true", help="Do not automatically open the browser.")

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    io: ConsoleIO | None = None,
    clock: Clock | None = None,
    repo_root: Path | None = None,
    notifier: Notifier | None = None,
    launcher: TerminalLauncher | None = None,
    scheduler: SystemdUserScheduler | None = None,
    menu: DesktopMenuProtocol | None = None,
    runtime_adapter: RuntimeAdapter | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    console = io or ConsoleIO.stdio()
    app_paths = AppPaths.from_env(
        config_home=args.config_home,
        data_home=args.data_home,
        state_home=args.state_home,
    )
    ctx = CLIContext(
        app_paths=app_paths,
        clock=clock or SystemClock(),
        io=console,
        json_output=bool(args.json),
        workspace_override=args.workspace,
        repo_root=repo_root or REPO_ROOT,
        notifier=notifier or LinuxDesktopNotifier(),
        launcher=launcher or TerminalLauncher(),
        scheduler=scheduler or SystemdUserScheduler(),
        menu=menu or DesktopMenu(),
        runtime_override=runtime_adapter,
    )
    handlers = {
        "init": _cmd_init,
        "workspace": _cmd_workspace,
        "workflow": _cmd_workflow,
        "today": _cmd_today,
        "responsibilities": _cmd_responsibilities,
        "commitments": _cmd_commitments,
        "waiting": _cmd_waiting,
        "objectives": _cmd_objectives,
        "blockers": _cmd_blockers,
        "risks": _cmd_risks,
        "projects": _cmd_projects,
        "checkin": _cmd_checkin,
        "capture": _cmd_capture,
        "trigger": _cmd_trigger,
        "pause": _cmd_pause,
        "resume": _cmd_resume,
        "schedule": _cmd_schedule,
        "runs": _cmd_runs,
        "status": _cmd_status,
        "doctor": _cmd_doctor,
        "menu": _cmd_menu,
        "web": _cmd_web,
    }
    try:
        return handlers[args.command](ctx, args)
    except (
        ConfigError,
        DesktopMenuError,
        DomainValidationError,
        PathSecurityError,
        SchedulerError,
        StorageError,
        WorkflowDefinitionError,
    ) as exc:
        if ctx.json_output:
            console.write_line(json.dumps({"error": str(exc)}))
        else:
            sys.stderr.write(f"ERROR: {exc}\n")
            _maybe_hold(ctx, args)
        return 1
