# Professional Accountability Workflow

An active, persistent daily accountability workflow designed for software engineers.

## Checkpoints

- **Morning (`morning`)**: ~3 minutes at the start of the working day. Reviews carried-forward objectives, active responsibilities, due commitments, waiting follow-ups, blockers, and risks to confirm one primary objective and a concrete first action.
- **Midday (`midday`)**: ~1–2 minutes mid-day. Checks meaningful progress, displaced priorities, urgent commitments, and blockers needing escalation.
- **Daily shutdown (`shutdown`)**: ~3–5 minutes at the end of the working day. Captures accomplished work, closes or carries forward objectives, notes emerging commitments, records tomorrow's first meaningful action, and writes `daily/YYYY-MM-DD.md`.
- **Weekly reflection (`weekly`)**: planned for Phase 4.

## Manual & Scheduled Usage

```sh
eos init
eos today
eos checkin morning
eos capture "Waiting on infra team for staging capacity" --kind waiting --owner infra --follow-up 2026-12-17
eos checkin shutdown
```
