# 0005. Scheduling and Linux desktop notifications

Date: 2026-12-15

## Status

Accepted

## Context

Passive questionnaires fail when engineers are busy. Engineer OS must proactively notify the user at configured working times without triggering expensive AI sessions automatically, creating endless reminder loops, or firing outside working hours and during leave. On Linux, desktop notification daemons and `notify-send` versions vary in whether interactive action buttons (`--action` / `--wait`) are supported (for example, `notify-send` 0.7.9 lacks `--action`).

## Decision

1. Isolate scheduling logic in a pure, clock-injectable planner (`evaluate_checkpoint`) that handles working days, working hours, IANA timezones and DST transitions, pause windows, snooze windows, duplicate run prevention, at most `max_reminders` (default `1`) additional reminders, and marking overdue uncompleted runs as `missed` without creating catch-up backlogs.
2. Abstract OS timer management behind a `Scheduler` protocol, with `SystemdUserScheduler` as the initial Linux implementation. Generate per-checkpoint `.service` and `.timer` user units with `Persistent=false` so suspended or powered-off machines do not burst stale notifications on wake; let the active window determine whether a checkpoint is still relevant.
3. Abstract desktop notifications behind a `Notifier` protocol, with `LinuxDesktopNotifier` probing `notify-send --help` for `--action` support:
   - When supported, offer `[Start]`, `[Snooze]`, and `[Skip]` actions with a bounded wait.
   - When unsupported or when no desktop session is reachable, deliver a plain notification (with the exact `eos checkin <checkpoint>` command) or record a graceful non-fatal delivery error.
4. Launch interactive sessions in `tmux` or a detected/configured Linux terminal emulator (`alacritty`, `gnome-terminal`, `kitty`, `konsole`, `x-terminal-emulator`) using explicit argv lists (`shell=False`).

## Consequences

- Scheduling rules are 100% deterministically testable with `FakeClock` and fake command runners.
- Users on older `libnotify` distributions or headless environments receive clear CLI fallbacks instead of crashes.
- Notifications stay lightweight and never invoke an AI runtime until the user explicitly chooses to start.
