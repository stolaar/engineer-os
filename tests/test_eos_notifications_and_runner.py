from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.cli import main as eos_main  # noqa: E402
from engineer_os.config import WorkspaceConfig  # noqa: E402
from engineer_os.domain.models import WorkflowRunStatus  # noqa: E402
from engineer_os.interaction.launcher import TerminalLauncher  # noqa: E402
from engineer_os.interaction.menu import DesktopMenu, MenuExecResult  # noqa: E402
from engineer_os.interaction.notifications import (  # noqa: E402
    LinuxDesktopNotifier,
    NotificationRequest,
    NotifyExecResult,
)
from engineer_os.logging_utils import StructuredLogger  # noqa: E402
from engineer_os.paths import AppPaths  # noqa: E402
from engineer_os.scheduling.clock import FakeClock  # noqa: E402
from engineer_os.scheduling.planner import ScheduleAction  # noqa: E402
from engineer_os.storage.sqlite_store import WorkspaceStore  # noqa: E402
from engineer_os.workflows.accountability import ConsoleIO  # noqa: E402
from engineer_os.workflows.runner import CheckpointTriggerRunner  # noqa: E402


class NotificationsAndLauncherTest(unittest.TestCase):
    def test_actionable_notify_send_and_legacy_fallback(self) -> None:
        seen: list[list[str]] = []

        def runner_with_actions(argv: list[str], _timeout: int) -> NotifyExecResult:
            seen.append(list(argv))
            if "--help" in argv:
                return NotifyExecResult(0, "--action=TEXT\n--wait\n", "")
            return NotifyExecResult(0, "start\n", "")

        notifier = LinuxDesktopNotifier(notify_send_path="/usr/bin/notify-send", runner=runner_with_actions)
        res = notifier.send(
            NotificationRequest(title="Morning", body="Ready", fallback_command="eos checkin morning")
        )
        self.assertTrue(res.delivered)
        self.assertTrue(res.supports_actions)
        self.assertEqual(res.action_selected, "start")
        self.assertIn("--action=start=Start", seen[1])

        # Legacy libnotify 0.7.9 without --action/--wait falls back cleanly
        legacy_seen: list[list[str]] = []

        def runner_legacy(argv: list[str], _timeout: int) -> NotifyExecResult:
            legacy_seen.append(list(argv))
            if "--help" in argv:
                return NotifyExecResult(0, "Usage: notify-send <SUMMARY> [BODY]", "")
            return NotifyExecResult(0, "", "")

        legacy = LinuxDesktopNotifier(notify_send_path="/usr/bin/notify-send", runner=runner_legacy)
        res2 = legacy.send(
            NotificationRequest(title="Morning", body="Ready", fallback_command="eos checkin morning")
        )
        self.assertTrue(res2.delivered)
        self.assertFalse(res2.supports_actions)
        self.assertIsNone(res2.action_selected)
        self.assertIn("Run: eos checkin morning", legacy_seen[1][-1])

    def test_missing_or_failing_notifier_returns_clean_error(self) -> None:
        missing = LinuxDesktopNotifier(which_fn=lambda _name: None)
        res = missing.send(NotificationRequest(title="Test", body="Body"))
        self.assertFalse(res.delivered)
        self.assertIn("notify-send not found", res.error or "")

        failing = LinuxDesktopNotifier(
            notify_send_path="/usr/bin/notify-send",
            runner=lambda _argv, _t: NotifyExecResult(1, "", "Cannot open display"),
        )
        res2 = failing.send(NotificationRequest(title="Test", body="Body"))
        self.assertFalse(res2.delivered)
        self.assertIn("Cannot open display", res2.error or "")

    def test_terminal_launcher_builds_argv_without_shell_and_handles_tmux(self) -> None:
        spawned: list[list[str]] = []
        launcher = TerminalLauncher(
            python_executable="/usr/bin/python3",
            src_root=ROOT / "src",
            which_fn=lambda name: f"/usr/bin/{name}" if name in ("tmux", "alacritty") else None,
            spawner=lambda argv: spawned.append(list(argv)),
            env={"TMUX": "/tmp/tmux-1000/default,123,0"},
        )
        res = launcher.launch_checkin("morning", "work", preference="auto")
        self.assertTrue(res.launched)
        self.assertEqual(res.backend, "tmux")
        self.assertEqual(spawned[0][:3], ["/usr/bin/tmux", "new-window", "-n"])
        self.assertIn("morning", spawned[0])

    def test_dunstify_auto_selected_when_notify_send_lacks_actions(self) -> None:
        seen: list[list[str]] = []

        def fake_runner(argv: list[str], _timeout: int) -> NotifyExecResult:
            seen.append(list(argv))
            if argv[0] == "/usr/bin/notify-send" and "--help" in argv:
                return NotifyExecResult(0, "Usage: notify-send <SUMMARY> [BODY]", "")
            if argv[0] == "/usr/bin/dunstify":
                return NotifyExecResult(0, "start\n", "")
            return NotifyExecResult(1, "", "unexpected call")

        notifier = LinuxDesktopNotifier(
            which_fn=lambda name: f"/usr/bin/{name}" if name in ("notify-send", "dunstify") else None,
            runner=fake_runner,
        )
        caps = notifier.capabilities()
        self.assertEqual(caps["backend"], "dunstify")
        self.assertTrue(caps["supports_actions"])

        res = notifier.send(
            NotificationRequest(title="Morning", body="Ready", fallback_command="eos checkin morning")
        )
        self.assertTrue(res.delivered)
        self.assertEqual(res.backend, "dunstify")
        self.assertTrue(res.supports_actions)
        self.assertEqual(res.action_selected, "start")
        dunstify_calls = [cmd for cmd in seen if cmd[0] == "/usr/bin/dunstify"]
        self.assertEqual(len(dunstify_calls), 1)
        self.assertIn("start,Start", dunstify_calls[0])
        self.assertIn("snooze,Snooze", dunstify_calls[0])
        self.assertIn("skip,Skip", dunstify_calls[0])

        # Dismissed dunstify notification prints close-reason code "2" -> action_selected is None
        dismissed_notifier = LinuxDesktopNotifier(
            dunstify_path="/usr/bin/dunstify",
            runner=lambda _argv, _t: NotifyExecResult(0, "2\n", ""),
        )
        res2 = dismissed_notifier.send(NotificationRequest(title="Morning", body="Ready"))
        self.assertTrue(res2.delivered)
        self.assertEqual(res2.backend, "dunstify")
        self.assertIsNone(res2.action_selected)

    def test_desktop_menu_rofi_and_zenity(self) -> None:
        rofi_calls: list[tuple[list[str], str | None]] = []

        def rofi_runner(argv: list[str], stdin_text: str | None) -> MenuExecResult:
            rofi_calls.append((list(argv), stdin_text))
            if "-lines" in argv:
                return MenuExecResult(0, "Review PR #42\n", "")
            return MenuExecResult(0, "Quick capture\n", "")

        rofi_menu = DesktopMenu(
            which_fn=lambda name: "/usr/bin/rofi" if name == "rofi" else None,
            runner=rofi_runner,
        )
        self.assertEqual(rofi_menu.detect_backend(), "rofi")
        self.assertEqual(rofi_menu.pick("EOS", ["Quick capture", "Today's summary"]), "Quick capture")
        self.assertEqual(rofi_menu.prompt_text("Capture"), "Review PR #42")
        self.assertEqual(rofi_calls[0][0][:3], ["/usr/bin/rofi", "-dmenu", "-i"])

        zenity_menu = DesktopMenu(
            which_fn=lambda name: "/usr/bin/zenity" if name == "zenity" else None,
            runner=lambda argv, _stdin: MenuExecResult(0, "activity\n", ""),
        )
        self.assertEqual(zenity_menu.detect_backend(), "zenity")
        self.assertEqual(zenity_menu.pick("Kind", ["activity", "blocker"]), "activity")


class TriggerRunnerAndMiddayTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Tuesday 2026-12-15 09:05 UTC
        self.clock = FakeClock(datetime(2026, 12, 15, 9, 5, tzinfo=timezone.utc))
        self.paths = AppPaths.from_env({"ENGINEER_OS_HOME": self.tmp.name})
        self.ws = self.paths.workspace("work")
        self.ws.ensure_layout()
        self.cfg = WorkspaceConfig.create_default("work", timezone_name="UTC", provider="none")
        self.store = WorkspaceStore(self.ws.db_file, clock=self.clock)
        self.logger = StructuredLogger(self.paths, clock=self.clock)

    def test_trigger_lifecycle_start_snooze_skip_and_logging(self) -> None:
        self.store.create_commitment("Send weekly note", "Manager", due_date="2026-12-15")
        spawned: list[list[str]] = []
        launcher = TerminalLauncher(
            which_fn=lambda name: "/usr/bin/alacritty" if name == "alacritty" else None,
            spawner=lambda argv: spawned.append(list(argv)),
            env={},
        )

        # 1. Snooze action on morning
        snooze_notifier = LinuxDesktopNotifier(
            notify_send_path="/usr/bin/notify-send",
            runner=lambda argv, _t: NotifyExecResult(
                0, "--action --wait" if "--help" in argv else "snooze", ""
            ),
        )
        runner = CheckpointTriggerRunner(
            self.cfg, self.store, snooze_notifier, launcher, clock=self.clock, logger=self.logger
        )
        out1 = runner.trigger("morning")
        self.assertEqual(out1.decision.action, ScheduleAction.NOTIFY)
        assert out1.run is not None
        self.assertEqual(out1.run.status, WorkflowRunStatus.SNOOZED)
        self.assertEqual(spawned, [])

        # Immediately re-triggering during snooze does nothing
        out2 = runner.trigger("morning")
        self.assertEqual(out2.decision.action, ScheduleAction.SKIP_SNOOZED)

        # Advance past snooze (15m) and select "start"
        self.clock.advance(timedelta(minutes=20))
        start_notifier = LinuxDesktopNotifier(
            notify_send_path="/usr/bin/notify-send",
            runner=lambda argv, _t: NotifyExecResult(
                0, "--action --wait" if "--help" in argv else "start", ""
            ),
        )
        runner2 = CheckpointTriggerRunner(
            self.cfg, self.store, start_notifier, launcher, clock=self.clock, logger=self.logger
        )
        out3 = runner2.trigger("morning")
        self.assertEqual(out3.decision.action, ScheduleAction.REMIND)
        assert out3.run is not None
        self.assertEqual(out3.run.status, WorkflowRunStatus.IN_PROGRESS)
        self.assertEqual(len(spawned), 1)

        # Structured log written without secrets
        self.logger.log("secret_check", api_token="must-not-appear")
        log_text = self.logger.log_file.read_text(encoding="utf-8")
        self.assertNotIn("must-not-appear", log_text)
        self.assertIn("checkpoint_notified", log_text)

    def test_cli_pause_resume_schedule_runs_and_midday_checkin(self) -> None:
        answers = [
            "p",  # progress made on primary objective?
            "Investigated query plan",  # note
            "n",  # new blocker?
        ]
        outputs: list[str] = []
        io = ConsoleIO(
            read_line=lambda _p: answers.pop(0) if answers else "",
            write_line=lambda s="": outputs.append(s),
        )
        with mock.patch.dict(os.environ, {"ENGINEER_OS_HOME": self.tmp.name}):
            self.assertEqual(eos_main(["init", "--timezone", "UTC", "--provider", "none"], io=io, clock=self.clock), 0)
            self.assertEqual(
                eos_main(["objectives", "add", "Reduce p95 ingestion latency below 200ms"], io=io, clock=self.clock),
                0,
            )
            self.assertEqual(
                eos_main(["checkin", "midday", "--no-ai"], io=io, clock=self.clock),
                0,
            )
            self.assertEqual(
                eos_main(["pause", "--until", "2026-12-31", "--reason", "PTO"], io=io, clock=self.clock),
                0,
            )
            self.assertEqual(eos_main(["resume"], io=io, clock=self.clock), 0)
            outputs.clear()
            self.assertEqual(eos_main(["--json", "schedule", "preview"], io=io, clock=self.clock), 0)
            preview = json.loads("\n".join(outputs))
            self.assertEqual(len(preview["units"]), 8)

    def test_cli_menu_quick_capture_checkin_and_toggle_pause(self) -> None:
        outputs: list[str] = []
        io = ConsoleIO(read_line=lambda _p: "", write_line=lambda s="": outputs.append(s))
        spawned: list[list[str]] = []
        notified: list[str] = []

        launcher = TerminalLauncher(
            which_fn=lambda name: "/usr/bin/alacritty" if name == "alacritty" else None,
            spawner=lambda argv: spawned.append(list(argv)),
            env={},
        )
        notifier = LinuxDesktopNotifier(
            dunstify_path="/usr/bin/dunstify",
            runner=lambda argv, _t: (notified.append(" ".join(argv)), NotifyExecResult(0, "", ""))[1],
        )

        # Menu that selects Quick capture -> text -> kind
        menu_responses = ["Quick capture\n", "Follow up on ClickHouse migration\n", "blocker\n"]
        rofi_menu = DesktopMenu(
            which_fn=lambda name: "/usr/bin/rofi" if name == "rofi" else None,
            runner=lambda _argv, _stdin: MenuExecResult(0, menu_responses.pop(0), ""),
        )

        with mock.patch.dict(os.environ, {"ENGINEER_OS_HOME": self.tmp.name}):
            self.assertEqual(eos_main(["init", "--timezone", "UTC", "--provider", "none"], io=io, clock=self.clock), 0)

            # 1. Interactive menu -> Quick capture
            outputs.clear()
            rc = eos_main(
                ["--json", "menu"],
                io=io,
                clock=self.clock,
                notifier=notifier,
                launcher=launcher,
                menu=rofi_menu,
            )
            self.assertEqual(rc, 0)
            captured = json.loads("\n".join(outputs))
            self.assertEqual(captured["action"], "capture")
            self.assertEqual(captured["result"]["kind"], "blocker")
            self.assertEqual(len(notified), 1)

            # 2. Direct hotkey action -> launch morning check-in
            outputs.clear()
            rc2 = eos_main(
                ["--json", "menu", "--action", "morning"],
                io=io,
                clock=self.clock,
                notifier=notifier,
                launcher=launcher,
                menu=rofi_menu,
            )
            self.assertEqual(rc2, 0)
            self.assertEqual(len(spawned), 1)
            self.assertIn("morning", spawned[0])

            # 3. Direct hotkey action -> today summary (uses --hold)
            rc3 = eos_main(
                ["--json", "menu", "--action", "today"],
                io=io,
                clock=self.clock,
                notifier=notifier,
                launcher=launcher,
                menu=rofi_menu,
            )
            self.assertEqual(rc3, 0)
            self.assertEqual(len(spawned), 2)
            self.assertIn("--hold", spawned[1])

            # 4. Toggle pause -> paused, then toggle again -> resumed
            outputs.clear()
            self.assertEqual(
                eos_main(
                    ["--json", "menu", "--action", "toggle-pause"],
                    io=io,
                    clock=self.clock,
                    notifier=notifier,
                    launcher=launcher,
                    menu=rofi_menu,
                ),
                0,
            )
            self.assertEqual(json.loads("\n".join(outputs))["paused_until"], "indefinite")

            outputs.clear()
            self.assertEqual(
                eos_main(
                    ["--json", "menu", "--action", "toggle-pause"],
                    io=io,
                    clock=self.clock,
                    notifier=notifier,
                    launcher=launcher,
                    menu=rofi_menu,
                ),
                0,
            )
            self.assertIsNone(json.loads("\n".join(outputs))["paused_until"])

            # 5. eos doctor --test-notification sends an interactive test notification
            outputs.clear()
            test_notifier = LinuxDesktopNotifier(
                dunstify_path="/usr/bin/dunstify",
                runner=lambda _argv, _t: NotifyExecResult(0, "start\n", ""),
            )
            rc_doc = eos_main(
                ["--json", "doctor", "--test-notification"],
                io=io,
                clock=self.clock,
                notifier=test_notifier,
                launcher=launcher,
                menu=rofi_menu,
            )
            self.assertEqual(rc_doc, 0)
            doc_payload = json.loads("\n".join(outputs))
            test_checks = [c for c in doc_payload["checks"] if c["check"] == "notification_test"]
            self.assertEqual(len(test_checks), 1)
            self.assertTrue(test_checks[0]["delivered"])
            self.assertEqual(test_checks[0]["backend"], "dunstify")
            self.assertEqual(test_checks[0]["action_selected"], "start")

    def test_cli_menu_ai_capture_launches_kitty(self) -> None:
        outputs: list[str] = []
        io = ConsoleIO(read_line=lambda _p: "", write_line=lambda s="": outputs.append(s))
        spawned: list[list[str]] = []
        launcher = TerminalLauncher(
            which_fn=lambda name: f"/home/user/.local/bin/{name}" if name == "kitty" else None,
            spawner=lambda argv: spawned.append(list(argv)),
            env={},
        )
        rofi_menu = DesktopMenu(
            which_fn=lambda name: "/usr/bin/rofi" if name == "rofi" else None,
            runner=lambda _argv, _stdin: MenuExecResult(0, "Promised Alex the migration summary by Friday\n", ""),
        )
        with mock.patch.dict(os.environ, {"ENGINEER_OS_HOME": self.tmp.name}):
            self.assertEqual(
                eos_main(["init", "--timezone", "UTC", "--provider", "antigravity"], io=io, clock=self.clock),
                0,
            )
            outputs.clear()
            rc = eos_main(
                ["--json", "menu", "--action", "capture", "--terminal", "kitty"],
                io=io,
                clock=self.clock,
                launcher=launcher,
                menu=rofi_menu,
            )
            self.assertEqual(rc, 0)
            payload = json.loads("\n".join(outputs))
            self.assertTrue(payload["launched"])
            self.assertEqual(payload["backend"], "kitty")
            self.assertEqual(len(spawned), 1)
            self.assertEqual(spawned[0][0], "/home/user/.local/bin/kitty")
            self.assertIn("capture", spawned[0])
            self.assertIn("--hold", spawned[0])
            self.assertIn("Promised Alex the migration summary by Friday", spawned[0])


if __name__ == "__main__":
    unittest.main()
