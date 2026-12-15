# Engineer OS Roadmap

This roadmap tracks implementation phases, milestones, dependencies, and verified progress for Engineer OS. Items are checked off only after implementation and verification checks pass.

---

## Phase 0 — Discovery, Documentation, ADRs & Rename Cleanup

**Dependencies:** None

**Acceptance criteria:**
- Baseline repository assessment completed and baseline tests recorded.
- `ROADMAP.md` and `CHANGELOG.md` created and maintained.
- `GLOSSARY.md` extended with canonical workflow, trigger, checkpoint, runtime adapter, workspace, workflow run, skill, and subagent terminology.
- Architectural decision records (`0002`–`0005`) created under `docs/adr/`.
- Credential resolution supports `ENGINEER_OS_CREDENTIALS` / `~/.config/engineer-os/credentials.toml` while preserving backward compatibility with `ENGINEERING_AI_SETUP_CREDENTIALS` / `~/.config/engineering-ai-setup/credentials.toml` across all 5 identical `credentials.py` copies.
- `README.md` and `.gitignore` updated for Engineer OS without hardcoded machine-specific paths.

**Milestones:**
- [x] Baseline test suite and repository audit completed
- [x] `ROADMAP.md`, `CHANGELOG.md`, and `GLOSSARY.md` updated
- [x] ADRs `0002`–`0005` documented
- [x] Backward-compatible credentials path migration and tests verified
- [x] `README.md` and `.gitignore` cleaned up

---

## Phase 1 — Local Accountability Foundation (Manual CLI & Persistent State)

**Dependencies:** Phase 0

**Acceptance criteria:**
- `eos` CLI runnable via `bin/eos`, `python3 -m engineer_os`, and `pyproject.toml` entry point using pure Python 3.11+ standard library.
- Isolated XDG workspace initialization, switching, export, and backup (`eos init`, `eos workspace ...`) with `0o700`/`0o600` permissions and directory-traversal protection.
- Typed domain models and state-transition validation for all 12 accountability entities (`Responsibility`, `Project`, `Commitment`, `WaitingItem`, `Objective`, `Action`, `Blocker`, `Risk`, `Decision`, `Activity`, `Reflection`, `WorkflowRun`).
- SQLite persistence (WAL mode, foreign keys, schema migrations, audit log, integrity check) as single source of truth for structured state, plus generated daily Markdown summaries.
- Workflow discovery (`workflows/professional-accountability/workflow.yaml`) and self-contained `skills/professional-accountability/` passing `bin/validate_skills.py` and `bin/install.py`.
- Deterministic CLI commands (`today`, `responsibilities`, `commitments`, `waiting`, `objectives`, `blockers`, `risks`, `projects`, `capture`, `checkin morning`, `checkin shutdown`, `status`, `doctor`) usable without AI.

**Milestones:**
- [x] Package skeleton, XDG workspace paths, and validated TOML configuration
- [x] Domain schemas, validation rules, and SQLite persistence with migrations & audit trail
- [x] Workflow manifest and self-contained `professional-accountability` skill
- [x] Deterministic CLI commands and manual morning/shutdown check-ins
- [x] Phase 1 unit tests and CLI smoke verification passing

---

## Phase 2 — Active Engagement (Scheduling, Notifications, Midday & Run Tracking)

**Dependencies:** Phase 1

**Acceptance criteria:**
- Timezone- and DST-aware scheduling planner supporting working days, working hours, pause windows, snooze, duplicate prevention, max 1 reminder, and graceful missed-checkpoint handling.
- `Scheduler` abstraction with Linux `systemd --user` timer/service generation (`Persistent=false`) and safe command execution.
- Capability-aware `LinuxDesktopNotifier` (`notify-send --action` when supported, documented CLI-hint fallback on older `libnotify`, graceful failure when desktop session is unavailable).
- Safe `TerminalLauncher` supporting `tmux` and common Linux terminals without shell interpolation.
- `eos trigger`, `eos checkin midday`, `eos pause`, `eos resume`, `eos schedule`, and `eos runs` operational with structured JSONL logging.

**Milestones:**
- [x] Injectable clock and DST-aware checkpoint schedule evaluator
- [x] `systemd --user` scheduler and `eos schedule` commands
- [x] Desktop notification and terminal/tmux launcher integrations with fallbacks
- [x] Midday course-correction check-in, pause/resume, and trigger runner
- [x] Phase 2 scheduling, notification, and runner tests passing

---

## Phase 3 — AI Runtime Integration, Context Continuity & Safe State Mutation

**Dependencies:** Phase 2

**Acceptance criteria:**
- Capability-based `RuntimeAdapter` contract with `CodexRuntimeAdapter` (primary), `ClaudeRuntimeAdapter` (secondary), and `AntigravityRuntimeAdapter` (experimental), reusing existing authenticated CLIs without token extraction or private APIs.
- Bounded `ContextAssembler` enforcing trust boundaries (`trusted_workflow_instructions` vs `untrusted_workspace_data` vs `user_input`), excluding secrets/other workspaces, and preventing unbounded growth.
- Validated structured operation proposals (`ai/operations.py`) verifying schema, domain rules, and existing entity IDs, requiring explicit human confirmation before mutating state.
- AI-assisted `eos capture` and `eos checkin morning|midday|shutdown` with graceful fallback to deterministic mode when AI is disabled or unavailable.
- Optional opt-in real-runtime integration tests (`EOS_RUN_INTEGRATION_TESTS=1`) and full privacy/data-handling documentation.

**Milestones:**
- [x] `RuntimeAdapter` contract and `codex`, `claude`, and `agy` adapters
- [x] Bounded context assembly with trust boundaries and operation schema validation
- [x] Confirmation-gated AI integration in `eos capture` and `eos checkin` with graceful fallback
- [x] Phase 3 unit tests, opt-in integration tests, and updated `README.md` documentation

---

## Phase 4 — Ownership and Reflection

**Dependencies:** Phase 3

**Acceptance criteria:**
- Weekly reflection workflow (`eos run weekly-reflection`) synthesizing confirmed weekly outcomes, commitments, blockers, communication gaps, and at most 2–3 practical adjustments.
- Project health workflow identifying stale projects, missing next actions, and stakeholder communication gaps while distinguishing confirmed progress from hypotheses.
- One-on-one preparation workflow (`eos run prepare-1on1`) generating editable draft agendas from confirmed workspace history.
- Configurable stale-responsibility detection and personal behavioral indicators.

**Milestones:**
- [ ] Weekly reflection workflow and Markdown weekly reports
- [ ] Project health check and hypothesis/progress tracking
- [ ] One-on-one agenda generator (`eos run prepare-1on1`)
- [ ] Phase 4 tests and documentation

---

## Phase 5 — Portability and Public Release

**Dependencies:** Phase 4

**Acceptance criteria:**
- Additional runtime adapters or capability refinements based on user feedback.
- Improved installation and packaging (`pipx` / `uv tool` / distribution docs).
- Extension documentation for authoring new workflows and runtime adapters.
- Synthetic example workspace fixtures.
- Public release security review, CI workflow, `CONTRIBUTING.md`, and complete daily workflow walkthrough.

**Milestones:**
- [ ] Extension guide and synthetic example workspace
- [ ] Security & privacy audit checklist verified
- [ ] CI configuration and `CONTRIBUTING.md`
- [ ] Public release readiness review
