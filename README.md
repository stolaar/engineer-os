# Portable Agent Skills

A vendor-agnostic home for reusable AI agent skills. Each skill has one canonical `SKILL.md`; vendor directories are installation targets, not sources of truth.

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

```

## Credentials

Helpers that reach a data store read their own secrets from a shared credentials file at `~/.config/engineering-ai-setup/credentials.toml` (override with `ENGINEERING_AI_SETUP_CREDENTIALS` in the host environment). Agents never read it; they pass `--env <name>` and the helper resolves the connection, rejecting environments it does not support. The file must be `chmod 600`.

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
ExecStart=%h/.pyenv/versions/3.13.12/bin/python3 %h/.claude/skills/review-report/scripts/publish_server.py --target work.bitbucket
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
