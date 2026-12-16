from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.ai.context import ContextAssembler, ContextBudget  # noqa: E402
from engineer_os.ai.operations import (  # noqa: E402
    OperationValidationError,
    apply_confirmed_operations,
    validate_operations,
)
from engineer_os.cli import main as eos_main  # noqa: E402
from engineer_os.config import WorkspaceConfig  # noqa: E402
from engineer_os.domain.models import Provenance  # noqa: E402
from engineer_os.paths import AppPaths  # noqa: E402
from engineer_os.runtime.base import ExecutionResult, RuntimeCapabilities, RuntimeInfo  # noqa: E402
from engineer_os.scheduling.clock import FakeClock  # noqa: E402
from engineer_os.storage.sqlite_store import WorkspaceStore  # noqa: E402
from engineer_os.workflows.accountability import ConsoleIO  # noqa: E402


class FakeRuntimeAdapter:
    def __init__(
        self,
        *,
        available: bool = True,
        result: ExecutionResult | None = None,
        interactive_rc: int = 0,
    ) -> None:
        self.name = "fake-codex"
        self.available = available
        self.result = result
        self.interactive_rc = interactive_rc
        self.prompts_seen: list[str] = []

    def detect(self) -> RuntimeInfo:
        return RuntimeInfo(
            name=self.name,
            available=self.available,
            version="1.0.0" if self.available else None,
            binary="/usr/bin/fake" if self.available else None,
            capabilities=RuntimeCapabilities(True, True, True, False),
            detail="fake runtime",
        )

    def run_non_interactive(
        self,
        prompt: str,
        *,
        json_schema: dict | None = None,
        model: str | None = None,
        timeout_seconds: int = 120,
        cwd: Path | None = None,
    ) -> ExecutionResult:
        self.prompts_seen.append(prompt)
        if self.result is not None:
            return self.result
        return ExecutionResult(ok=False, provider=self.name, returncode=1, raw_output="", error="boom")

    def run_interactive(self, prompt: str, *, model: str | None = None, cwd: Path | None = None) -> int:
        self.prompts_seen.append(prompt)
        return self.interactive_rc


class ContextAndOperationsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock(datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc))
        self.paths = AppPaths.from_env({"ENGINEER_OS_HOME": self.tmp.name})
        self.ws = self.paths.workspace("work")
        self.ws.ensure_layout()
        self.cfg = WorkspaceConfig.create_default("work", timezone_name="UTC")
        self.store = WorkspaceStore(self.ws.db_file, clock=self.clock)

    def test_context_assembly_enforces_budget_and_trust_boundaries(self) -> None:
        self.store.create_objective("Finish migration validation", "2026-12-15", first_action="Run shadow query")
        self.store.create_objective("Carried over objective", "2026-12-14")
        for i in range(12):
            self.store.create_responsibility(f"Responsibility #{i} " + ("x" * 120))
        # Unrelated workspace data must never leak
        other_ws = self.paths.workspace("personal")
        other_ws.ensure_layout()
        other_store = WorkspaceStore(other_ws.db_file, clock=self.clock)
        other_store.create_responsibility("SECRET_PERSONAL_ITEM_DO_NOT_LEAK")

        budget = ContextBudget(max_responsibilities=5, max_total_chars=2500)
        assembler = ContextAssembler(self.cfg, self.ws, self.store, budget=budget)
        ctx = assembler.assemble("capture", date(2026, 12, 15), user_input="Promised update to PM")

        self.assertTrue(ctx.truncated)
        self.assertLessEqual(len(ctx.prompt), 2500)
        self.assertIn("<trusted_workflow_instructions>", ctx.prompt)
        self.assertIn("<untrusted_workspace_data>", ctx.prompt)
        self.assertIn("<user_input>", ctx.prompt)
        self.assertNotIn("SECRET_PERSONAL_ITEM_DO_NOT_LEAK", ctx.prompt)

    def test_operation_validation_rejects_unknown_ops_and_hallucinated_ids(self) -> None:
        with self.assertRaisesRegex(OperationValidationError, "Unsupported"):
            validate_operations(
                {
                    "assistant_message": "Ok",
                    "questions": [],
                    "proposed_operations": [{"op": "DeleteAllData"}],
                },
                self.store,
                default_date=date(2026, 12, 15),
            )

        with self.assertRaisesRegex(OperationValidationError, "not found"):
            validate_operations(
                {
                    "assistant_message": "Done",
                    "questions": [],
                    "proposed_operations": [{"op": "CompleteCommitment", "id": "comm-doesnotexist"}],
                },
                self.store,
                default_date=date(2026, 12, 15),
            )

        # Missing owner / stakeholder on WaitingItem / Commitment defaults cleanly instead of failing
        proposal = validate_operations(
            {
                "assistant_message": "Captured waiting item and commitment.",
                "questions": ["Who owns the deployment approval?"],
                "proposed_operations": [
                    {"op": "CreateWaitingItem", "title": "Deployment approval"},
                    {"op": "CreateCommitment", "title": "Share rollout notes"},
                ],
            },
            self.store,
            default_date=date(2026, 12, 15),
        )
        self.assertEqual(proposal.operations[0].params["owner"], "unspecified")
        self.assertEqual(proposal.operations[1].params["stakeholder"], "unspecified")

    def test_capture_and_checkin_confirmation_and_graceful_fallback(self) -> None:
        with mock.patch.dict(os.environ, {"ENGINEER_OS_HOME": self.tmp.name}):
            # Initialize via CLI
            out_buf: list[str] = []
            io_init = ConsoleIO(read_line=lambda _p: "", write_line=lambda s="": out_buf.append(s))
            self.assertEqual(eos_main(["init", "--timezone", "UTC", "--provider", "codex"], io=io_init, clock=self.clock), 0)

            # 1. AI proposes CreateCommitment + CreateWaitingItem; user selects only item 1
            fake_rt = FakeRuntimeAdapter(
                result=ExecutionResult(
                    ok=True,
                    provider="fake-codex",
                    returncode=0,
                    raw_output="{}",
                    parsed_json={
                        "assistant_message": "Captured commitment to Alice.",
                        "questions": [],
                        "proposed_operations": [
                            {
                                "op": "CreateCommitment",
                                "title": "Send migration update",
                                "stakeholder": "Alice",
                                "due_date": "2026-12-17",
                            },
                            {
                                "op": "CreateWaitingItem",
                                "title": "Staging capacity",
                                "owner": "Infra",
                                "follow_up_date": "2026-12-16",
                            },
                        ],
                    },
                )
            )
            answers = ["1"]  # confirm only item 1!
            out_buf.clear()
            io_cap = ConsoleIO(read_line=lambda _p: answers.pop(0), write_line=lambda s="": out_buf.append(s))
            code = eos_main(
                ["capture", "Promised Alice a migration update on Thursday"],
                io=io_cap,
                clock=self.clock,
                runtime_adapter=fake_rt,
            )
            self.assertEqual(code, 0)

            store = WorkspaceStore(self.ws.db_file, clock=self.clock)
            comms = store.list_commitments()
            waits = store.list_waiting_items()
            self.assertEqual(len(comms), 1)
            self.assertEqual(comms[0].provenance, Provenance.AI_SUGGESTED_CONFIRMED)
            self.assertEqual(len(waits), 0)  # item 2 was NOT confirmed

            # 2. If AI fails, capture falls back gracefully to deterministic capture
            failing_rt = FakeRuntimeAdapter(
                result=ExecutionResult(ok=False, provider="fake-codex", returncode=124, raw_output="", error="timeout", timed_out=True)
            )
            fallback_answers = ["y"]
            out_buf.clear()
            io_fb = ConsoleIO(read_line=lambda _p: fallback_answers.pop(0), write_line=lambda s="": out_buf.append(s))
            code = eos_main(
                ["capture", "Prod incident displaced objective"],
                io=io_fb,
                clock=self.clock,
                runtime_adapter=failing_rt,
            )
            self.assertEqual(code, 0)
            self.assertIn("falling back to deterministic capture", "\n".join(out_buf))
            self.assertEqual(len(store.list_activities()), 1)

            # 3. AI check-in fallback when runtime unavailable completes cleanly
            unavailable_rt = FakeRuntimeAdapter(available=False)
            morning_answers = ["Verify ingestion lag evidence", "Query staging metrics", "n"]
            out_buf.clear()
            io_chk = ConsoleIO(read_line=lambda _p: morning_answers.pop(0), write_line=lambda s="": out_buf.append(s))
            code = eos_main(
                ["checkin", "morning"],
                io=io_chk,
                clock=self.clock,
                runtime_adapter=unavailable_rt,
            )
            self.assertEqual(code, 0)
            self.assertIn("Morning plan confirmed", "\n".join(out_buf))

    def test_apply_confirmed_operations_records_audit_trail(self) -> None:
        proposal = validate_operations(
            {
                "assistant_message": "Adding risk",
                "questions": [],
                "proposed_operations": [
                    {
                        "op": "CreateRisk",
                        "title": "Replica lag spike during backfill",
                        "mitigation_action": "Cap batch rate at 500 rows/s",
                    }
                ],
            },
            self.store,
            default_date=date(2026, 12, 15),
        )
        applied = apply_confirmed_operations(proposal.operations, self.store)
        self.assertEqual(len(applied), 1)
        entries = self.store.list_audit_entries()
        self.assertEqual(entries[0].actor, "user_confirmed_ai_proposal")


if __name__ == "__main__":
    unittest.main()
