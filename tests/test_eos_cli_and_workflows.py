from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.cli import main as eos_main  # noqa: E402
from engineer_os.scheduling.clock import FakeClock  # noqa: E402
from engineer_os.workflows.accountability import ConsoleIO  # noqa: E402
from engineer_os.workflows.definition import WorkflowDefinitionError, discover_workflows, parse_simple_yaml  # noqa: E402
from tests.support import load_module  # noqa: E402

install_mod = load_module(ROOT / "bin" / "install.py", "install_for_eos_test")
validate_mod = load_module(ROOT / "bin" / "validate_skills.py", "validate_for_eos_test")


class FakeIO:
    def __init__(self, answers: list[str] | None = None) -> None:
        self._answers = list(answers or [])
        self.outputs: list[str] = []

    def console(self) -> ConsoleIO:
        def _read(_prompt: str) -> str:
            return self._answers.pop(0) if self._answers else ""

        def _write(text: str = "") -> None:
            self.outputs.append(text)

        return ConsoleIO(read_line=_read, write_line=_write)

    def joined(self) -> str:
        return "\n".join(self.outputs)


class WorkflowAndSkillTest(unittest.TestCase):
    def test_discovers_professional_accountability_workflow(self) -> None:
        workflows = discover_workflows(ROOT)
        names = [wf.name for wf in workflows]
        self.assertIn("professional-accountability", names)
        pa = next(wf for wf in workflows if wf.name == "professional-accountability")
        self.assertIn("morning", pa.checkpoints)
        self.assertIn("midday", pa.checkpoints)
        self.assertIn("shutdown", pa.checkpoints)

    def test_yaml_parser_rejects_tabs(self) -> None:
        with self.assertRaises(WorkflowDefinitionError):
            parse_simple_yaml("name: bad\n\tchild: 1\n")

    def test_professional_accountability_skill_is_valid_and_installable(self) -> None:
        skill_dir = ROOT / "skills" / "professional-accountability"
        self.assertEqual(validate_mod.validate_skill(skill_dir), [])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "skills"
            install_mod.install({"skills": dest}, force=False, root=ROOT)
            self.assertTrue((dest / "professional-accountability" / "SKILL.md").is_file())
            self.assertTrue((dest / "professional-accountability" / "references" / "domain-rules.md").is_file())


class CLIEndToEndPhase1Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock(datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc))
        self.env_patcher = mock.patch.dict(os.environ, {"ENGINEER_OS_HOME": self.tmp.name})
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)

    def run_cli(self, argv: list[str], answers: list[str] | None = None) -> tuple[int, str]:
        fio = FakeIO(answers)
        code = eos_main(argv, io=fio.console(), clock=self.clock, repo_root=ROOT)
        return code, fio.joined()

    def test_init_workspace_crud_today_and_manual_checkins(self) -> None:
        code, out = self.run_cli(["init", "--timezone", "UTC", "--provider", "none"])
        self.assertEqual(code, 0, out)

        code, out = self.run_cli(["workflow", "list", "--json"])
        self.assertEqual(code, 0)
        wf_payload = json.loads(out)
        self.assertTrue(wf_payload["workflows"][0]["enabled"])

        # Add responsibility, commitment, waiting item, risk, blocker
        code, out = self.run_cli(
            ["--json", "responsibilities", "add", "Ingestion pipeline health", "--priority", "high", "--next-action", "Verify lag"]
        )
        self.assertEqual(code, 0)
        resp_id = json.loads(out)["id"]

        code, out = self.run_cli(
            [
                "--json",
                "commitments",
                "add",
                "Share migration status",
                "--stakeholder",
                "Engineering Manager",
                "--due",
                "2026-12-15",
                "--responsibility",
                resp_id,
            ]
        )
        self.assertEqual(code, 0)
        comm_id = json.loads(out)["id"]

        code, out = self.run_cli(
            [
                "--json",
                "capture",
                "Waiting for staging quota bump",
                "--kind",
                "waiting",
                "--owner",
                "Platform Team",
                "--follow-up",
                "2026-12-15",
                "--no-ai",
                "--yes",
            ]
        )
        self.assertEqual(code, 0)
        wait_id = json.loads(out)["created"]["id"]

        # Deterministic morning check-in
        morning_answers = [
            "Verify lag metrics and publish findings",  # primary objective
            "Run lag query against staging",  # first action
            "n",  # add secondary objective?
        ]
        code, out = self.run_cli(["checkin", "morning", "--no-ai"], answers=morning_answers)
        self.assertEqual(code, 0, out)
        self.assertIn("Morning plan confirmed", out)

        code, out = self.run_cli(["--json", "today"])
        self.assertEqual(code, 0)
        today_data = json.loads(out)
        self.assertEqual(len(today_data["today_objectives"]), 1)
        self.assertEqual(len(today_data["due_today_commitments"]), 1)
        self.assertEqual(len(today_data["waiting_needing_followup"]), 1)
        obj_id = today_data["today_objectives"][0]["id"]

        # Deterministic shutdown check-in: complete objective, log accomplishment, set tomorrow's action
        shutdown_answers = [
            "c",  # complete today's objective
            "Published lag verification evidence",  # accomplished
            "n",  # emerging commitment?
            "Review staging quota approval",  # tomorrow's first action
            "Clean shutdown at 17:00",  # closing note
        ]
        code, out = self.run_cli(["checkin", "shutdown", "--no-ai"], answers=shutdown_answers)
        self.assertEqual(code, 0, out)
        daily_md = Path(self.tmp.name) / "data" / "engineer-os" / "workspaces" / "work" / "daily" / "2026-12-15.md"
        self.assertTrue(daily_md.is_file())
        md_text = daily_md.read_text(encoding="utf-8")
        self.assertIn("Verify lag metrics and publish findings", md_text)
        self.assertIn("Review staging quota approval", md_text)

        # Fulfill commitment, resolve waiting, verify status & doctor & workspace switching
        self.assertEqual(self.run_cli(["commitments", "fulfill", comm_id])[0], 0)
        self.assertEqual(self.run_cli(["waiting", "resolve", wait_id])[0], 0)
        self.assertEqual(self.run_cli(["workspace", "create", "personal", "--timezone", "UTC"])[0], 0)
        self.assertEqual(self.run_cli(["workspace", "use", "personal"])[0], 0)
        code, out = self.run_cli(["--json", "responsibilities", "list"])
        self.assertEqual(json.loads(out), [])  # isolated from work workspace

        self.assertEqual(self.run_cli(["workspace", "use", "work"])[0], 0)
        code, out = self.run_cli(["--json", "status"])
        self.assertEqual(code, 0)
        status_payload = json.loads(out)
        self.assertEqual(status_payload["db_integrity"], "ok")
        self.assertEqual(len(status_payload["today_runs"]), 2)
        self.assertEqual(self.run_cli(["doctor"])[0], 0)
        self.assertEqual(obj_id[:4], "obj-")


if __name__ == "__main__":
    unittest.main()
