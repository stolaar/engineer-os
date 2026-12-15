from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.config import WorkspaceConfig, with_paused  # noqa: E402
from engineer_os.domain.models import WorkflowRunStatus  # noqa: E402
from engineer_os.paths import AppPaths  # noqa: E402
from engineer_os.scheduling.clock import FakeClock  # noqa: E402
from engineer_os.scheduling.planner import ScheduleAction, evaluate_checkpoint, resolve_local_wall_time  # noqa: E402
from engineer_os.scheduling.systemd import CommandResult, SystemdUserScheduler  # noqa: E402
from engineer_os.storage.sqlite_store import WorkspaceStore  # noqa: E402


class SchedulePlannerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = AppPaths.from_env({"ENGINEER_OS_HOME": self.tmp.name})
        self.ws = self.paths.workspace("work")
        self.ws.ensure_layout()
        self.cfg = WorkspaceConfig.create_default("work", timezone_name="America/New_York")
        self.store = WorkspaceStore(self.ws.db_file)

    def test_working_day_and_window_checks(self) -> None:
        # Saturday 2026-12-19 09:00 EST (14:00 UTC) -> not a working day
        sat = datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc)
        dec = evaluate_checkpoint(self.cfg, "morning", sat, None)
        self.assertEqual(dec.action, ScheduleAction.SKIP_NOT_WORKING_DAY)

        # Monday 2026-12-21 08:30 EST (13:30 UTC) -> before 09:00 window
        early = datetime(2026, 12, 21, 13, 30, tzinfo=timezone.utc)
        dec = evaluate_checkpoint(self.cfg, "morning", early, None)
        self.assertEqual(dec.action, ScheduleAction.SKIP_OUTSIDE_WINDOW)

        # Monday 2026-12-21 09:05 EST (14:05 UTC) -> due
        due = datetime(2026, 12, 21, 14, 5, tzinfo=timezone.utc)
        dec = evaluate_checkpoint(self.cfg, "morning", due, None)
        self.assertEqual(dec.action, ScheduleAction.NOTIFY)

        # Shutdown at 17:05 EST (22:05 UTC) -> valid even though work_end is 17:00
        shutdown_due = datetime(2026, 12, 21, 22, 5, tzinfo=timezone.utc)
        dec = evaluate_checkpoint(self.cfg, "shutdown", shutdown_due, None)
        self.assertEqual(dec.action, ScheduleAction.NOTIFY)

    def test_dst_spring_forward_and_fall_back_transitions(self) -> None:
        # America/New_York spring forward on Sunday 2026-03-08 (UTC-5 -> UTC-4 at 02:00)
        # Monday 2026-03-09 09:00 EDT is 13:00 UTC (not 14:00 UTC)
        mon_edt = datetime(2026, 3, 9, 13, 5, tzinfo=timezone.utc)
        dec = evaluate_checkpoint(self.cfg, "morning", mon_edt, None)
        self.assertEqual(dec.action, ScheduleAction.NOTIFY)
        self.assertEqual(dec.scheduled_for_utc, datetime(2026, 3, 9, 13, 0, tzinfo=timezone.utc))

        # Fall back on Sunday 2026-11-01 (UTC-4 -> UTC-5 at 02:00)
        # Monday 2026-11-02 09:00 EST is 14:00 UTC
        mon_est = datetime(2026, 11, 2, 14, 5, tzinfo=timezone.utc)
        dec_fall = evaluate_checkpoint(self.cfg, "morning", mon_est, None)
        self.assertEqual(dec_fall.action, ScheduleAction.NOTIFY)
        self.assertEqual(dec_fall.scheduled_for_utc, datetime(2026, 11, 2, 14, 0, tzinfo=timezone.utc))

        # Nonexistent 02:30 on spring-forward day resolves forward without crashing
        from zoneinfo import ZoneInfo

        resolved = resolve_local_wall_time(date(2026, 3, 8), "02:30", ZoneInfo("America/New_York"))
        self.assertEqual(resolved.tzinfo, timezone.utc)

    def test_pause_snooze_reminder_limit_and_missed_handling(self) -> None:
        due = datetime(2026, 12, 21, 14, 5, tzinfo=timezone.utc)
        paused_cfg = with_paused(self.cfg, paused_until="2026-12-25", reason="Holiday")
        self.assertEqual(
            evaluate_checkpoint(paused_cfg, "morning", due, None).action,
            ScheduleAction.SKIP_PAUSED,
        )

        # Create a run that was notified once
        run, _ = self.store.get_or_create_workflow_run(
            "professional-accountability",
            "morning",
            "2026-12-21",
            due.isoformat(),
            initial_status=WorkflowRunStatus.NOTIFIED,
        )
        # First unanswered re-check allows 1 reminder (max_reminders=1)
        self.assertEqual(
            evaluate_checkpoint(self.cfg, "morning", due + timedelta(minutes=20), run).action,
            ScheduleAction.REMIND,
        )
        run = self.store.update_workflow_run(run.id, status=WorkflowRunStatus.NOTIFIED, increment_reminder=True)
        # Second re-check stops reminding
        self.assertEqual(
            evaluate_checkpoint(self.cfg, "morning", due + timedelta(minutes=40), run).action,
            ScheduleAction.SKIP_REMINDER_LIMIT,
        )

        # Snooze suppresses until snooze_until elapses
        snoozed = self.store.update_workflow_run(
            run.id,
            status=WorkflowRunStatus.SNOOZED,
            snooze_until=(due + timedelta(minutes=30)).isoformat(),
        )
        self.assertEqual(
            evaluate_checkpoint(self.cfg, "morning", due + timedelta(minutes=15), snoozed).action,
            ScheduleAction.SKIP_SNOOZED,
        )

        # After active window ends, unanswered run becomes MARK_MISSED
        after_window = due + timedelta(hours=5)
        self.assertEqual(
            evaluate_checkpoint(self.cfg, "morning", after_window, snoozed).action,
            ScheduleAction.MARK_MISSED,
        )

        # Completed run never re-notifies
        completed = self.store.update_workflow_run(snoozed.id, status=WorkflowRunStatus.COMPLETED)
        self.assertEqual(
            evaluate_checkpoint(self.cfg, "morning", due + timedelta(minutes=50), completed).action,
            ScheduleAction.SKIP_ALREADY_DONE,
        )


class SystemdSchedulerTest(unittest.TestCase):
    def test_preview_install_and_remove_with_fake_runner(self) -> None:
        commands: list[list[str]] = []

        def fake_runner(argv: list[str]) -> CommandResult:
            commands.append(list(argv))
            return CommandResult(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            unit_dir = Path(tmp) / "systemd" / "user"
            sched = SystemdUserScheduler(
                unit_dir=unit_dir,
                python_executable="/usr/bin/python3",
                src_root=ROOT / "src",
                runner=fake_runner,  # type: ignore[arg-type]
            )
            cfg = WorkspaceConfig.create_default("work", timezone_name="UTC")
            units = sched.preview(cfg)
            self.assertEqual(len(units), 8)  # 4 checkpoints * (service + timer)
            timer_texts = [u.content for u in units if u.filename.endswith(".timer")]
            self.assertTrue(all("Persistent=false" in t for t in timer_texts))
            self.assertTrue(any("Mon,Tue,Wed,Thu,Fri *-*-* 09:00:00 UTC" in t for t in timer_texts))

            written = sched.install(cfg)
            self.assertEqual(len(written), 8)
            self.assertTrue((unit_dir / "engineer-os-work-morning.timer").is_file())
            self.assertTrue(any("daemon-reload" in cmd for cmd in commands))

            removed = sched.remove("work")
            self.assertEqual(len(removed), 8)
            self.assertFalse((unit_dir / "engineer-os-work-morning.timer").exists())


if __name__ == "__main__":
    unittest.main()
