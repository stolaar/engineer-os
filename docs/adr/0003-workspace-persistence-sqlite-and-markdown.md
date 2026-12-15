# 0003. Workspace persistence with SQLite and generated Markdown

Date: 2026-12-15

## Status

Accepted

## Context

Professional accountability state spans responsibilities, projects, commitments, waiting items, daily objectives, actions, blockers, risks, decisions, activities, reflections, and workflow runs. The system must support atomic updates, schema versioning and migrations, safe concurrent access (for example, background timers and interactive CLI sessions), workspace isolation, auditability, data export, backup, and human inspection without relying on provider-specific conversation histories or keeping personal state in the public git repository.

## Decision

1. Store all user configuration and state outside the repository under XDG base directories (overridable via `ENGINEER_OS_HOME` or `XDG_CONFIG_HOME` / `XDG_DATA_HOME` / `XDG_STATE_HOME`):
   - `~/.config/engineer-os/config.toml` and `~/.config/engineer-os/workspaces/<name>.toml` (`0o600`, directories `0o700`).
   - `~/.local/share/engineer-os/workspaces/<name>/` containing `state/accountability.db`, `projects/`, `daily/`, `weekly/`, `artifacts/`, and `backups/`.
   - `~/.local/state/engineer-os/logs/` and `~/.local/state/engineer-os/workflow-runs/`.
2. Use a single SQLite database (`accountability.db`) per workspace as the sole source of truth for structured domain state and `audit_log`, configured with `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, `0o600` file permissions, and forward-only numbered schema migrations.
3. Generate human-readable Markdown summaries (such as `daily/YYYY-MM-DD.md`) from confirmed SQLite state as inspection artifacts rather than a second competing source of truth.
4. Provide deterministic export (`eos workspace export`), online SQLite backup (`eos workspace backup` using `sqlite3.Connection.backup`), and integrity checking (`PRAGMA integrity_check`).

## Consequences

- Concurrent CLI and timer invocations cannot corrupt structured state or produce split-brain files.
- Every state mutation is atomic and recorded in `audit_log` with actor and timestamp.
- Users can inspect, export, back up, or delete any workspace cleanly without touching the git repository.
