# Professional Accountability Domain Rules

## Entities

- **Responsibility**: ongoing area of ownership; persists across days until explicitly completed or archived.
- **Project**: bounded engineering initiative with acceptance criteria, next action, and stakeholder update tracking.
- **Commitment**: explicit promise made to a named `stakeholder`; persists until fulfilled, renegotiated, or cancelled.
- **Waiting item**: unresolved external dependency with an `owner` and a `follow_up_date`.
- **Objective**: concrete daily outcome (`primary` or `secondary`) for a `target_date`. Incomplete objectives must be resolved, carried forward, or explicitly dropped — never silently deleted.
- **Action**: specific actionable next step linked to a responsibility, project, objective, or risk.
- **Blocker**: active impediment preventing progress, with optional escalation target.
- **Risk**: potential future problem, paired with a mitigation action where appropriate.
- **Decision**: agreed or pending decision.
- **Activity**: confirmed work, interruption, communication, or note that actually occurred.
- **Reflection**: periodic observation with at most 3 practical adjustments.
- **Workflow run**: checkpoint execution record (`scheduled`, `notified`, `snoozed`, `in_progress`, `completed`, `skipped`, `missed`).

## Non-Negotiable Invariants

- Never delete commitments silently.
- Never present hypotheses or guesses as established progress.
- Treat skipped or missed checkpoints as neutral gaps, never performance failures.
