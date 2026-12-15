# Glossary

**Artefact kind**: a type of canonical file this repository installs into hosts. Currently installable kinds via `bin/install.py` are *skills* (folders with `SKILL.md`) and *sub-agent profiles* (Markdown files in `agents/`).

**Environment**: a named target, such as `dev`, that a data-store helper knows how to reach. Each helper lists the environment names it accepts in its `ENVIRONMENTS` table; the connection details, including database names, come from the credentials file. Agents pick one with `--env`.

**Credentials file**: the shared TOML file of secrets, grouped as `[<environment>.<store>]`, that only helpers read. Defaults to `~/.config/engineer-os/credentials.toml` (override with `ENGINEER_OS_CREDENTIALS`), with transparent fallback to `~/.config/engineering-ai-setup/credentials.toml` (`ENGINEERING_AI_SETUP_CREDENTIALS`). Agents never open it.

**Skill**: a reusable, vendor-neutral capability packaged as a self-contained directory (`skills/<name>/SKILL.md` with optional `references/`, `scripts/`, and `assets/`) that instructs an AI agent how to perform a specific activity.

**Subagent**: an independently delegated role with a defined responsibility, deliverable, and execution context, defined canonically in `agents/<name>.md`.

**Workflow**: a repeatable process (defined under `workflows/<name>/`) that coordinates deterministic operations, AI capabilities, user interaction, and persistent state.

**Trigger**: a mechanism that initiates a workflow or workflow checkpoint, such as scheduled timer execution, manual CLI invocation, session startup, or future event-based triggers.

**Checkpoint**: a specific scheduled or manually initiated interaction within a workflow (such as morning planning, midday course correction, or daily shutdown) that requires user attention or produces a meaningful outcome.

**Runtime adapter**: a capability-based integration boundary between Engineer OS and an existing authenticated AI agent runtime (such as OpenAI Codex, Claude Code, or Antigravity).

**Workspace**: an isolated collection of configuration, persistent state, history, and generated artifacts belonging to a particular professional or personal context (for example `work` or `personal`).

**Workflow run**: an identifiable execution record of a workflow or checkpoint, including its status (`scheduled`, `notified`, `snoozed`, `in_progress`, `completed`, `skipped`, `missed`), timestamps, reminder count, and resulting artifacts.
