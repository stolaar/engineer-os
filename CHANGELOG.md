# Changelog

All notable changes to Engineer OS will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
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

### Changed
- Set `antigravity` as the default AI runtime provider for `eos init` and `eos workspace create`.
- Updated all 5 skill `credentials.py` copies to prefer `ENGINEER_OS_CREDENTIALS` and `~/.config/engineer-os/credentials.toml`, while transparently falling back to `ENGINEERING_AI_SETUP_CREDENTIALS` and `~/.config/engineering-ai-setup/credentials.toml`.
- Updated `README.md` and `.gitignore` for the `engineer-os` repository name, fixing a stray markdown fence and removing a hardcoded `.pyenv` interpreter path from the example systemd unit.
