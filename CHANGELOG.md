# Changelog

All notable changes to Engineer OS will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `infra-flow-sim` skill: seeded discrete-event infrastructure simulator (`scripts/flowsim.ts`) supporting `source`, `service` (fixed/adaptive concurrency, queues, rate limits, key limits, HPA autoscaling), `stream` (partitions, retention), `consumer` (batching, `commit`/`retry`/`block` failure policies), edges (sync/async/pub-sub, timeouts, retries, connection pools, circuit breakers), faults, guardrails, `validate`, `simulate`, `sweep`, `calibrate`, and `render` into a self-contained interactive HTML page with Web Worker re-simulation.
- `drawio-flow` skill: `scripts/drawio_flow.py render` turns a validated JSON flow spec (nodes, edges, optional swimlanes, `TB`/`LR`) into an importable `.drawio` file with automatic layered layout, loop routing and optional PNG/SVG/PDF export through the draw.io desktop CLI; `check` validates any `.drawio` file, including compressed pages.
- Local Web Dashboard (`eos web`):
  - Pure-stdlib loopback-only HTTP server (`web/server.py`) and graph/flow builder (`web/graph_data.py`) reading SQLite state and `audit_log`.
  - Interactive browser UI (`web/static/`) featuring Relationship & Stakeholder Graph (force-directed and layered hierarchy with pan/zoom/drag and neighborhood highlight), Movement Flow (clickable Sankey lifecycle ribbons + chronological daily swimlane), Activity Ledger table, multi-facet filter rail (search, time window, entity types, status, priority, person/stakeholder, unlinked toggle), and right-hand Entity Inspector with full audit history.
- Desktop ergonomics quick win:
  - Added `dunstify` actionable notification backend (`-A key,Label`) in `interaction/notifications.py`, automatically selected when `notify-send` lacks `--action`/`--wait` (e.g. `libnotify` 0.7.9).
  - Added `rofi` / `zenity` desktop launcher (`interaction/menu.py`) and `eos menu` CLI (`--action capture|morning|midday|shutdown|today|toggle-pause`, `--kind`, `--backend`) for zero-terminal quick capture and one-hotkey check-ins.
  - Added `--hold` flag to `eos today` and generalized `TerminalLauncher.launch_eos_command` for terminal popup views; updated `eos doctor` to report the active notification backend and desktop menu backend.
- Phase 3 AI runtime integration & context continuity:
  - Capability-based `RuntimeAdapter` contract (`runtime/base.py`) and registry (`runtime/registry.py`) with `CodexRuntimeAdapter` (`codex`, primary), `ClaudeRuntimeAdapter` (`claude`, secondary), and `AntigravityRuntimeAdapter` (`agy`, experimental).
  - Controlled `ContextAssembler` (`ai/context.py`) with item/character caps, explicit `<trusted_workflow_instructions>` / `<untrusted_workspace_data>` / `<user_input>` trust delimiters, and workspace/credential isolation.
  - Strict structured operation schema and validator (`ai/operations.py`) verifying operation names, domain rules, and existing workspace entity IDs with explicit user confirmation before applying writes.
  - AI-assisted `eos capture` and `eos checkin` flows with `--no-ai`, `--interactive`, and automatic graceful fallback to deterministic mode on runtime unavailability or error.
  - Updated `eos doctor` with runtime detection and cloud-context privacy disclosure, plus updated `README.md` documentation.
  - Added [docs/accountability-guide.md](docs/accountability-guide.md) documenting entity lifecycles, status transitions, `eos capture` behavior, and daily examples, linked from `README.md`.
- Phase 2 active engagement & scheduling:
  - Structured JSONL logger (`logging_utils.py`) with owner-only permissions and secret key redaction.
  - Clock abstraction (`scheduling/clock.py`) and timezone/DST-aware checkpoint evaluator (`scheduling/planner.py`) supporting working days/hours, pause windows, snooze, duplicate prevention, max 1 reminder, and missed-checkpoint marking.
  - `Scheduler` protocol and Linux `systemd --user` unit generator/manager (`scheduling/systemd.py`) with `Persistent=false`.
  - Capability-aware `LinuxDesktopNotifier` (`interaction/notifications.py`) supporting `notify-send --action` with automatic plain-notification + CLI fallback on older `libnotify`.
  - Safe argv-only `TerminalLauncher` (`interaction/launcher.py`) for `tmux` and Linux terminal emulators.
  - `CheckpointTriggerRunner` (`workflows/runner.py`) and CLI commands (`trigger`, `pause`, `resume`, `schedule`, `runs`, `checkin midday`).
- Phase 1 local accountability foundation:
  - `pyproject.toml`, `bin/eos`, and `src/engineer_os/` pure-stdlib Python 3.11+ package.
  - Isolated XDG workspace layout (`paths.py`) with `0o700`/`0o600` permissions and directory-traversal protection.
  - Validated TOML configuration (`config.py`) with system timezone detection and zero hardcoded personal defaults.
  - Explicit domain models and state-transition validation (`domain/models.py`, `domain/validation.py`) for all 12 accountability entities.
  - Versioned SQLite workspace store (`storage/migrations.py`, `storage/sqlite_store.py`) with WAL mode, audit log, online backup, JSON export, and integrity checks.
  - Workflow discovery (`workflows/definition.py`) and `workflows/professional-accountability/workflow.yaml`.
  - Self-contained `skills/professional-accountability/` skill and reference documents.
  - Deterministic `eos` CLI (`init`, `workspace`, `workflow`, `today`, `responsibilities`, `commitments`, `waiting`, `objectives`, `blockers`, `risks`, `projects`, `checkin`, `capture`, `status`, `doctor`).
- `ROADMAP.md` tracking Phases 0–5 milestones, dependencies, and verified progress.
- `CHANGELOG.md` to record completed changes, fixes, architectural updates, and breaking changes.
- Extended `GLOSSARY.md` with definitions for `Skill`, `Subagent`, `Workflow`, `Trigger`, `Checkpoint`, `Runtime adapter`, `Workspace`, and `Workflow run`.
- Architectural decision records under `docs/adr/`:
  - `0002-python-package-and-cli-architecture.md`
  - `0003-workspace-persistence-sqlite-and-markdown.md`
  - `0004-runtime-adapter-and-agent-integration.md`
  - `0005-scheduling-and-linux-notifications.md`

### Fixed
- Fixed `ContextAssembler.assemble` in `ai/context.py` crashing with `TypeError: argument of type 'Objective' is not iterable` when `today_objectives` or `unfinished_previous_objectives` were non-empty.
- Fixed `TerminalLauncher` in `interaction/launcher.py` to use `sys.executable` instead of `shutil.which("python3")` so launched terminal sessions inherit the active Python 3.11+ interpreter under minimal desktop/i3 `PATH`s.
- Fixed `AntigravityRuntimeAdapter.run_non_interactive` to pass prompts via `--print=<prompt>` (since `agy --print -` treats `-` literally), add `--disable-slash-commands`, and unwrap `agy`'s JSON output envelope (`structured_output` / `response` / `status: "ERROR"`).

### Changed
- Set `antigravity` as the default AI runtime provider for `eos init` and `eos workspace create`.
- Updated all 5 skill `credentials.py` copies to prefer `ENGINEER_OS_CREDENTIALS` and `~/.config/engineer-os/credentials.toml`, while transparently falling back to `ENGINEERING_AI_SETUP_CREDENTIALS` and `~/.config/engineering-ai-setup/credentials.toml`.
- Updated `README.md` and `.gitignore` for the `engineer-os` repository name, fixing a stray markdown fence and removing a hardcoded `.pyenv` interpreter path from the example systemd unit.
