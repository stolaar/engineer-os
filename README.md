# Engineer OS

An open-source, local-first, agent-agnostic toolkit for software engineers combining portable skills, sub-agent profiles, and persistent scheduled workflows. Each skill has one canonical `SKILL.md`; vendor directories are installation targets, not sources of truth.

## Professional Accountability CLI (`eos`)

Engineer OS includes a pure-Python 3.11+ CLI without external runtime dependencies. Install it globally in an isolated environment with `uv` (recommended), or run `./bin/eos` directly from the repository checkout:

```sh
uv tool install -e .
```

See the [Professional Accountability Guide](docs/accountability-guide.md) for detailed entity lifecycles, status transitions, `eos capture` behavior (AI vs `--no-ai`), and worked daily examples.

### Quick start

```sh
eos init                                          # initializes ~/.config/engineer-os and ~/.local/share/engineer-os
eos responsibilities add "Database reliability" --priority high --next-action "Verify lag alert thresholds"
eos commitments add "Share migration update" --stakeholder "Tech Lead" --due 2026-12-18
eos waiting add "Staging capacity increase" --owner "Infra Team" --follow-up 2026-12-17
eos today
eos checkin morning                               # uses configured AI CLI, or pass --no-ai for deterministic mode
eos capture "Promised a migration summary on Thursday"
eos checkin midday
eos checkin shutdown                              # generates daily/YYYY-MM-DD.md
```

### Scheduling & Linux desktop notifications

Schedule working-day checkpoints via `systemd --user` timers (`Persistent=false` to avoid wake bursts):

```sh
./bin/eos schedule preview
./bin/eos schedule install
./bin/eos pause --until 2026-12-31 --reason "PTO"
./bin/eos resume
./bin/eos doctor
```

When a checkpoint becomes due, `eos trigger <checkpoint>` checks pause/working-hours/duplicate rules without invoking AI and sends an actionable desktop notification (`[Start]`, `[Snooze]`, `[Skip]`). It uses `notify-send` when `--action`/`--wait` are supported, automatically switches to `dunstify` when available on older `libnotify` systems (such as 0.7.9), and otherwise falls back to a plain notification displaying the exact `eos checkin <checkpoint>` command.

### Desktop menu & i3 hotkeys (`eos menu`)

Trigger quick captures, check-ins, today's summary, or pause/resume without opening a terminal first using `rofi` (or `zenity` fallback):

```sh
eos menu                          # open interactive action picker
eos menu --action capture         # jump straight to quick capture prompt
eos menu --action morning         # launch morning check-in in your terminal
```

Example `~/.config/i3/config` bindings:

```ini
bindsym $mod+e exec --no-startup-id eos menu
bindsym $mod+Shift+e exec --no-startup-id eos menu --action capture
```

### Local Web Dashboard (`eos web`)

Explore entity relationships, stakeholder links, lifecycle movement (Sankey + daily swimlane), and the SQLite `audit_log` ledger in a local-only browser UI (`127.0.0.1`):

```sh
eos web                 # starts on http://127.0.0.1:8765/ and opens your browser
eos web --port 9000 --no-open
```

### AI Runtimes, Privacy & Local Data Control

Engineer OS reuses your existing authenticated AI coding CLIs over their official interfaces (`antigravity` default, `codex`, `claude`) and works completely without AI (`--no-ai` or `provider = "none"`).

- **Data transmission notice**: Local-first storage does not mean local AI inference. When an external AI CLI (`codex`, `claude`, `agy`) is invoked, only the bounded context assembled for that checkpoint (`<untrusted_workspace_data>` and your prompt) is passed to that provider; credentials files and unrelated workspaces are never included.
- **Confirmation & audit trail**: AI proposes structured operations validated against domain schemas and existing IDs; state changes only persist after your explicit confirmation and are logged in SQLite `audit_log`.
- **Inspect, export, back up, or delete**:
  - Config: `~/.config/engineer-os/` (`0o600` files, `0o700` dirs)
  - Workspace DB & daily Markdown summaries: `~/.local/share/engineer-os/workspaces/<name>/`
  - Logs: `~/.local/state/engineer-os/logs/`
  - Export / backup: `eos workspace export -o backup.json` and `eos workspace backup`
  - Delete: remove `~/.config/engineer-os/workspaces/<name>.toml` and `~/.local/share/engineer-os/workspaces/<name>/`.

## Portable Skills & Sub-Agent Profiles

The layout follows the open Agent Skills convention, which is understood by Codex and supported by modern agent hosts:

```text
skills/<skill-name>/
├── SKILL.md          # required: YAML metadata and instructions
├── references/       # optional: read only when the skill calls for them
├── scripts/          # optional: deterministic helpers
└── assets/           # optional: files used in generated work
```

Reusable sub-agent profiles live separately in `agents/<agent-name>.md`. They
are instructions for an independently delegated role; they are not skills.

## Quick start: Codex

Create a skill, edit its instructions, validate it, then install it for your user account:

```sh
python3 bin/create_skill.py release-notes
# edit skills/release-notes/SKILL.md
python3 bin/validate_skills.py
python3 bin/install.py --kind skills --target codex --scope user
```

Restart Codex or start a new session after installing. Codex discovers the skill at `~/.codex/skills/release-notes/SKILL.md`.

## Install

`bin/install.py` copies the canonical skills and sub-agent profiles into a host's directories; it does not transform them. It validates everything first and checks every destination before copying, so an invalid artefact or an existing copy aborts the run with nothing installed. `__pycache__`, `*.pyc`, `.DS_Store` and `tests/` are never copied.

| Host | Command | Skills | Sub-agent profiles |
| --- | --- | --- | --- |
| Codex, user-wide | `python3 bin/install.py --target codex --scope user` | `~/.codex/skills` | not installed |
| Codex, this project | `python3 bin/install.py --target codex --scope project` | `.codex/skills` | not installed |
| Claude Code, user-wide | `python3 bin/install.py --target claude --scope user` | `~/.claude/skills` | `~/.claude/agents` |
| Claude Code, this project | `python3 bin/install.py --target claude --scope project` | `.claude/skills` | `.claude/agents` |
| Antigravity, user-wide | `python3 bin/install.py --target antigravity --scope user` | `~/.gemini/config/skills` | `~/.gemini/config/agents` |
| Antigravity, this project | `python3 bin/install.py --target antigravity --scope project` | `.agents/skills` | `.agents/agents` |
| Gemini-compatible project | `python3 bin/install.py --target gemini --scope project` | `.agents/skills` | not installed |
| Any path | `python3 bin/install.py --kind skills --dest /path/to/skills` | chosen path | |

`--kind` is `all` (default), `skills` or `agents`; `--scope project` is the default. Pass `--force` only when you deliberately want installed copies replaced. Commit `.codex/skills` or `.agents/skills` when the team should share the same workflow.

Gemini agent environments discover project skills under `.agents/skills`. For a Gemini host with a different global location, use `--dest`.

## Credentials

Helpers that reach a data store read their own secrets from a shared credentials file at `~/.config/engineer-os/credentials.toml` (override with `ENGINEER_OS_CREDENTIALS` in the host environment). For backward compatibility, helpers also fall back to the legacy path `~/.config/engineering-ai-setup/credentials.toml` (`ENGINEERING_AI_SETUP_CREDENTIALS`). Agents never read it; they pass `--env <name>` and the helper resolves the connection, rejecting environments it does not support. The file must be `chmod 600`.

```toml
[dev.clickhouse]
url = "https://clickhouse.example:8443"
user = "..."
password = "..."
database = "..."      # optional; default database for unqualified tables (ClickHouse's `default` otherwise)

[dev.mongodb]
uri = "mongodb+srv://..."
database = "..."

[dev.coralogix]
api_key = "..."
url = "https://api.<region>.coralogix.com"   # API base URL of your Coralogix region; the helper adds the DataPrime query path

[work.discord]
webhook_url = "https://discord.com/api/webhooks/..."
username = "..."      # optional; display name override
user_id = "..."       # optional; numeric Discord user id pinged with --mention-user

[work.bitbucket]
email = "..."         # Atlassian account email
api_token = "..."     # Bitbucket API token with scopes read:pullrequest:bitbucket and write:pullrequest:bitbucket; used by review-report's publish_server.py
```

### Review comment publish service

`review-report` reports post approved review comments to Bitbucket through a local service that runs next to the file server on `localhost:3901`. Run it as a user systemd unit, for example `~/.config/systemd/user/review-publish.service`:

```ini
[Unit]
Description=review-report comment publish service

[Service]
ExecStart=/path/to/python3.11+ %h/.claude/skills/review-report/scripts/publish_server.py --target work.bitbucket
Restart=on-failure

[Install]
WantedBy=default.target
```

`ExecStart` must use Python 3.11 or newer (the helpers read the credentials file with `tomllib`); the system `/usr/bin/python3` on older distributions is 3.10 and makes the service exit at startup. Then `systemctl --user daemon-reload && systemctl --user enable --now review-publish`. It listens on `127.0.0.1:3902`, accepts calls only from the file server's origin, and posts only for reports under `~/.local/state`.

Each helper lists the environment names it accepts (`dev`, `staging`, `prod` for the database helpers) in its `ENVIRONMENTS` table. Everything project-specific, including database names and the Coralogix region URL, belongs in the credentials file, so an environment works once its section exists here.

## Tests

```sh
python3 -m unittest
```

## Author a skill

```sh
python3 bin/create_skill.py database-migration
```

This creates `skills/database-migration/SKILL.md`. Give its front matter a specific name and a description that says both what the skill does and when it should activate. Keep universal instructions in `SKILL.md`; place information needed only for a particular path in `references/` and link to it from the skill.

Run `python3 bin/validate_skills.py` before committing. It verifies the directory shape, required metadata, and that each skill or profile name matches its folder or file name. Each skill folder must be self-contained (see `docs/adr/0001-self-contained-skill-folders.md`).

## Sub-agent profiles

Create a focused role profile when a task benefits from predictable delegation:

```sh
python3 bin/create_subagent.py test-reviewer
# edit agents/test-reviewer.md
```

The generated profile is vendor-neutral Markdown with `name` and `description`
front matter. Keep its remit, expected deliverable, and handoff criteria in the
profile; leave task-specific instructions to the delegating prompt.

`bin/install.py` installs profiles for Claude Code and Antigravity alongside skills.
Codex and Gemini currently configure sub-agents through their runtime/API
delegation settings rather than a shared profile-directory convention. Use the
canonical file in `agents/` as the source for those instructions, or pass an
explicit destination with `--dest` when your harness defines one.

## Distribution

This repository also contains a portable `plugin.json`, so it can be packaged by hosts that consume the Agent Plugins format. The scripts remain useful for local development and hosts that load skills directly from filesystem paths.

See the [Agent Skills specification](https://agentskills.io/specification), [Codex skill documentation](https://developers.openai.com/api/docs/guides/tools-skills), and [Gemini agent guidance](https://ai.google.dev/gemini-api/docs/custom-agents) for host behavior and current integration details.
