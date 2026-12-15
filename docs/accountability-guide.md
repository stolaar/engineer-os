# Professional Accountability Guide

This guide explains how Engineer OS models your work, how entity statuses behave across days, how `eos capture` works with and without AI, and how everything fits into a normal working day.

---

## 1. Choosing the Right Entity

Instead of putting everything into one generic to-do list, Engineer OS separates what you own, what you promised, who you are waiting on, and what outcome matters today:

| Entity | ID prefix | Use it for | Example |
| --- | --- | --- | --- |
| **Responsibility** | `resp-` | Ongoing ownership with no fixed end date | "Database ingestion reliability" |
| **Project** | `proj-` | Bounded initiative with acceptance criteria and a due date | "PostgreSQL 17 migration" |
| **Commitment** | `comm-` | An explicit promise you made to a specific person | "Send migration summary to Maya by Thursday" |
| **Waiting item** | `wait-` | Something you need from someone else, with a follow-up date | "Staging capacity increase from Infra Team" |
| **Objective** | `obj-` | A concrete outcome you intend to achieve on a specific day | "Verify whether ingestion delay explains row drift" |
| **Blocker** | `blk-` | An active impediment preventing progress right now | "Missing read grant on staging database" |
| **Risk** | `risk-` | A potential future problem and its mitigation | "Backfill saturates primary IOPS" |
| **Activity** | `ev-` | Confirmed progress, interruption, communication, or note | "Production incident displaced primary objective" |

---

## 2. Reading Entity IDs

When `eos` prints items, it shows each entity's stable identifier inside square brackets:

```text
[wait-e41dc71a] (open) on Infra Team | follow-up 2026-12-17: Staging capacity increase
```

Pass the ID **without the brackets** to update or resolve the item:

```sh
eos waiting follow-up wait-e41dc71a --next-follow-up 2026-12-19
eos waiting resolve wait-e41dc71a
```

---

## 3. Entity Lifecycles, Statuses, and Examples

Every status change is validated against explicit state-transition rules and recorded in the workspace `audit_log` so nothing disappears silently.

### Responsibilities (`resp-`)

Responsibilities persist across days until you explicitly pause, complete, or archive them.

- **Statuses**: `active`, `paused`, `completed`, `archived`
- **Allowed transitions**:
  - `active` → `paused` | `completed` | `archived`
  - `paused` → `active` | `completed` | `archived`
  - `completed` → `active` | `archived`
  - `archived` → *(terminal)*
- **Daily visibility & staleness**: Only `active` responsibilities appear in `eos today` and AI check-in context. If an `active` responsibility has no recorded progress for `accountability.stale_responsibility_days` (default `7` days), `eos today` flags it with `[stale]`.

```sh
# Add an ongoing responsibility
eos responsibilities add "Ingestion pipeline health" \
  --priority high \
  --next-action "Check consumer lag alerts"

# Record progress (updates last_meaningful_progress_at and resets staleness)
eos responsibilities update resp-a1b2c3d4 --progress --next-action "Verify DLQ replay fix"

# Temporarily step back, resume later, or finish
eos responsibilities pause resp-a1b2c3d4
eos responsibilities activate resp-a1b2c3d4
eos responsibilities complete resp-a1b2c3d4
eos responsibilities archive resp-a1b2c3d4

# Filter by status
eos responsibilities list --status active
eos responsibilities list --status archived
```

---

### Commitments (`comm-`)

Commitments track explicit promises made to a named `stakeholder`. They persist until fulfilled, renegotiated, or cancelled — **never silently deleted**.

- **Statuses**: `open`, `renegotiated`, `fulfilled`, `cancelled`
- **Allowed transitions**:
  - `open` → `fulfilled` | `renegotiated` | `cancelled`
  - `renegotiated` → `open` | `fulfilled` | `cancelled`
  - `fulfilled` → *(terminal)*
  - `cancelled` → *(terminal)*
- **Daily visibility**: Both `open` and `renegotiated` commitments appear in `eos today`, grouped into `OVERDUE`, `DUE TODAY`, and upcoming counts, and are surfaced in morning/midday notifications.

```sh
# Record a promise
eos commitments add "Share migration rollout plan" \
  --stakeholder "Maya" \
  --due 2026-12-18 \
  --priority high

# Move the deadline explicitly after aligning with the stakeholder
eos commitments renegotiate comm-12ab34cd \
  --due 2026-12-22 \
  --note "Aligned with Maya to move after production hotfix"

# Close it when delivered (or cancel if no longer needed)
eos commitments fulfill comm-12ab34cd --note "Sent rollout doc link in #platform"
eos commitments cancel comm-12ab34cd --note "Superseded by Q1 plan"

# View open vs historical fulfilled commitments
eos commitments
eos commitments list --status fulfilled
```

---

### Waiting Items (`wait-`)

Waiting items track external dependencies where someone else owes you an answer, review, or action. Every waiting item carries a `follow_up_date` (defaulting to `+2 days` if omitted).

- **Statuses**: `open`, `followed_up`, `resolved`, `cancelled`
- **Allowed transitions**:
  - `open` → `followed_up` | `resolved` | `cancelled`
  - `followed_up` → `open` | `followed_up` | `resolved` | `cancelled`
  - `resolved` → *(terminal)*
  - `cancelled` → *(terminal)*
- **Daily visibility**: Any `open` or `followed_up` item with `follow_up_date <= today` appears under **Waiting Items Needing Follow-Up** in `eos today` and checkpoint notifications.

```sh
# Record an external dependency
eos waiting add "Staging quota increase" \
  --owner "Infra Team" \
  --follow-up 2026-12-17

# Log that you pinged them and set the next follow-up date
eos waiting follow-up wait-e41dc71a --next-follow-up 2026-12-20

# Mark resolved once received (or cancel if moot)
eos waiting resolve wait-e41dc71a
eos waiting cancel wait-e41dc71a

# View active items vs full history
eos waiting
eos waiting list --all
```

---

### Daily Objectives (`obj-`)

Daily objectives represent concrete outcomes for a specific `target_date` (`primary` or `secondary`), distinct from ongoing responsibilities. Unfinished objectives from prior days do not vanish; morning planning surfaces them so you explicitly carry them forward or drop them.

- **Statuses**: `planned`, `in_progress`, `completed`, `carried_forward`, `dropped`
- **Allowed transitions**:
  - `planned` → `in_progress` | `completed` | `carried_forward` | `dropped`
  - `in_progress` → `completed` | `carried_forward` | `dropped`
  - `completed` / `carried_forward` / `dropped` → *(terminal)*

Prefer **outcome-oriented** objectives over generic tasks:
- Weak: `Work on database migration`
- Better: `Determine whether ingestion delay explains remaining row drift and document evidence`

```sh
eos objectives add "Verify lag metrics and publish staging evidence" \
  --rank primary \
  --first-action "Query lag histogram on staging"

eos objectives complete obj-9f8e7d6c
eos objectives carry-forward obj-9f8e7d6c --date 2026-12-16
eos objectives drop obj-9f8e7d6c
```

---

### Projects (`proj-`), Blockers (`blk-`), Risks (`risk-`), and Activities (`ev-`)

- **Projects** (`active`, `blocked`, `completed`, `archived`): track bounded multi-step initiatives with acceptance criteria, next actions, and `last_stakeholder_update_at`:
  ```sh
  eos projects add "PostgreSQL 17 cutover" --next-action "Run shadow replay" --due 2026-12-30
  eos projects update proj-11223344 --progress --stakeholder-update --next-action "Review cutover checklist"
  eos projects complete proj-11223344
  ```
- **Blockers** (`open`, `escalated`, `resolved`): track active impediments and who can unblock them:
  ```sh
  eos blockers add "Missing staging read grant" --escalation "DBA"
  eos blockers escalate blk-55667788 --escalation "Platform Lead"
  eos blockers resolve blk-55667788
  ```
- **Risks** (`open`, `mitigating`, `mitigated`, `realized`, `closed`): pair potential future problems with concrete mitigations:
  ```sh
  eos risks add "Backfill saturates primary IOPS" --mitigation "Throttle batch size to 500" --follow-up 2026-12-18
  eos risks mitigate risk-99aabbcc --mitigation "Verified 500 rows/s keeps CPU < 40%"
  eos risks close risk-99aabbcc
  ```
- **Activities** (`progress`, `interruption`, `communication`, `note`): immutable log of confirmed events. Recording `progress` linked to a responsibility or project automatically refreshes its `last_meaningful_progress_at` timestamp.

---

## 4. How `eos capture` Works (AI vs `--no-ai`)

`eos capture "<text>"` lets you record updates mid-day in seconds without running a full check-in.

### AI-assisted mode (default)

When an AI provider (`antigravity`, `codex`, or `claude`) is configured and `--no-ai` is not passed:

1. **Bounded context assembly**: `eos` packages a capped snapshot of your active workspace (existing IDs for responsibilities, projects, objectives, commitments, waiting items, blockers, risks, and recent activities). Credentials and other workspaces are never included. Workspace data and your input are wrapped in untrusted-data delimiters.
2. **Read-only structured interpretation**: Your configured AI CLI proposes structured JSON operations from an explicit allowlist (`CreateCommitment`, `CompleteCommitment`, `CreateWaitingItem`, `ResolveWaitingItem`, `ScheduleFollowUp`, `SetDailyObjective`, `CompleteObjective`, `CarryForwardObjective`, `RecordProgress`, `CreateBlocker`, `ResolveBlocker`, `CreateRisk`, `MitigateRisk`, `CreateResponsibility`, `UpdateResponsibility`, `CreateAction`).
3. **Local validation**: `eos` validates every proposed field and checks that every referenced ID actually exists in your workspace database. Hallucinated IDs or unknown operations are rejected.
4. **Human confirmation**: `eos` shows the proposed changes and asks before saving:
   ```text
   Proposed workspace updates:
     1. CreateCommitment: 'Send migration update' to Alex (due 2026-12-17)
     2. CreateWaitingItem: 'Staging quota increase' on Infra (follow-up 2026-12-16)
   Apply proposed updates? [y]es all / [n]o / comma-separated numbers:
   ```
   Type `y` to apply all, `1` to apply only item 1, or `n` to cancel. Confirmed items are saved with `provenance = ai_suggested_confirmed`.
5. **Graceful fallback**: If the AI CLI is unavailable, times out, or produces invalid output, `eos` automatically falls back to deterministic capture so your note is never lost.

### Deterministic mode (`--no-ai` or `provider = "none"`)

Skips AI completely and saves a single entity using explicit flags (`--kind` defaults to `activity`):

```sh
# Records an activity note (`ev-...`) in history without altering today's objectives
eos capture "Production incident displaced today's primary objective" --no-ai -y

# Create specific entity kinds deterministically
eos capture "Send rollout notes" --kind commitment --stakeholder "Alex" --due 2026-12-18 --no-ai -y
eos capture "Staging capacity bump" --kind waiting --owner "Infra" --follow-up 2026-12-17 --no-ai
eos capture "Staging DB lock contention" --kind blocker --owner "DBA" --no-ai -y
```

Supported `--kind` values: `activity`, `commitment`, `waiting`, `responsibility`, `blocker`, `risk`, `objective`.

> **Tip:** Running `eos capture "Production incident..." --no-ai -y` logs an activity note in `activities` so the interruption is preserved in history without silently dropping your primary objective. During `eos checkin midday` or `eos checkin shutdown`, you can then decide whether to resume, replace, or carry forward that objective.

---

## 5. A Day-in-the-Life Walkthrough

```sh
# 09:00 — Morning planning (~3 min): review carry-overs, commitments, follow-ups; set primary objective
eos checkin morning

# 11:15 — Quick capture while working
eos capture "Promised Maya the latency chart before 4pm"
eos capture "Infra approved staging quota; resolve waiting item"

# 13:00 — Midday course correction (~1-2 min): check progress or interruptions neutrally
eos checkin midday

# 17:00 — Daily shutdown (~3-5 min): close/carry forward objectives, log tomorrow's first action, write daily Markdown
eos checkin shutdown

# Inspect anytime without AI
eos today
eos status
```
