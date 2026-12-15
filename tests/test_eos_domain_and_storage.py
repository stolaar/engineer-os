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

from engineer_os.domain.models import (  # noqa: E402
    ActivityKind,
    BlockerStatus,
    CommitmentStatus,
    DecisionStatus,
    ObjectiveRank,
    ObjectiveStatus,
    Priority,
    ReflectionPeriod,
    ResponsibilityStatus,
    RiskStatus,
    WaitingStatus,
    WorkflowRunStatus,
)
from engineer_os.domain.validation import DomainValidationError, objective_outcome_hint  # noqa: E402
from engineer_os.paths import AppPaths  # noqa: E402
from engineer_os.scheduling.clock import FakeClock  # noqa: E402
from engineer_os.storage.sqlite_store import WorkspaceStore  # noqa: E402


class DomainAndStorageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock(datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc))
        self.paths = AppPaths.from_env({"ENGINEER_OS_HOME": self.tmp.name})
        self.ws_work = self.paths.workspace("work")
        self.ws_work.ensure_layout()
        self.store = WorkspaceStore(self.ws_work.db_file, clock=self.clock)

    def test_schema_migration_integrity_and_audit_trail(self) -> None:
        self.assertEqual(self.store.schema_version(), 1)
        ok, msg = self.store.check_integrity()
        self.assertTrue(ok, msg)

        resp = self.store.create_responsibility(
            "Database reliability", next_action="Review lag alerts", priority=Priority.HIGH
        )
        entries = self.store.list_audit_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].entity_id, resp.id)
        self.assertEqual(entries[0].action, "create")

    def test_workspace_isolation(self) -> None:
        self.store.create_responsibility("Work-only ownership")
        ws_personal = self.paths.workspace("personal")
        ws_personal.ensure_layout()
        personal_store = WorkspaceStore(ws_personal.db_file, clock=self.clock)
        self.assertEqual(len(self.store.list_responsibilities()), 1)
        self.assertEqual(len(personal_store.list_responsibilities()), 0)

    def test_all_entities_and_transition_rules(self) -> None:
        resp = self.store.create_responsibility("Platform ownership", next_action="Audit SLOs")
        proj = self.store.create_project(
            "PostgreSQL 17 migration",
            responsibility_id=resp.id,
            acceptance_criteria="Zero data drift",
            next_action="Run shadow replay",
            due_date="2026-12-20",
        )
        comm = self.store.create_commitment(
            "Send migration rollout summary",
            "Tech Lead",
            due_date="2026-12-15",
            responsibility_id=resp.id,
            project_id=proj.id,
        )
        wait = self.store.create_waiting_item(
            "Staging capacity increase",
            "Infra Team",
            follow_up_date="2026-12-15",
            project_id=proj.id,
        )
        obj = self.store.create_objective(
            "Verify ingestion delay explains discrepancy and document evidence",
            "2026-12-14",
            rank=ObjectiveRank.PRIMARY,
            first_action="Query lag histogram",
            responsibility_id=resp.id,
        )
        act = self.store.create_action("Compare row counts", objective_id=obj.id)
        blk = self.store.create_blocker("Missing read grant on staging", owner_or_escalation="DBA")
        risk = self.store.create_risk(
            "Backfill saturates primary IOPS", mitigation_action="Throttle batch size to 500"
        )
        dec = self.store.create_decision(
            "Use logical replication for cutover", status=DecisionStatus.AGREED, project_id=proj.id
        )
        ev = self.store.record_activity(
            "Validated 2M historical rows", kind=ActivityKind.PROGRESS, responsibility_id=resp.id, project_id=proj.id
        )
        ref = self.store.create_reflection(
            ReflectionPeriod.WEEKLY,
            "2026-12-07",
            "2026-12-11",
            "Focused mornings worked well.",
            adjustments=("Protect 09:00-11:00 block",),
        )
        run, created = self.store.get_or_create_workflow_run(
            "professional-accountability",
            "morning",
            "2026-12-15",
            "2026-12-15T09:00:00+00:00",
        )

        self.assertTrue(created)
        self.assertEqual(dec.status, DecisionStatus.AGREED)
        self.assertEqual(ev.kind, ActivityKind.PROGRESS)
        self.assertEqual(len(ref.adjustments), 1)
        self.assertIsNotNone(self.store.get_responsibility(resp.id).last_meaningful_progress_at)

        # Duplicate workflow run returns existing without creating second row
        run2, created2 = self.store.get_or_create_workflow_run(
            "professional-accountability",
            "morning",
            "2026-12-15",
            "2026-12-15T09:00:00+00:00",
        )
        self.assertFalse(created2)
        self.assertEqual(run.id, run2.id)

        # Valid transitions
        self.store.transition_action(act.id, self.store.get_action(act.id).status.__class__.DONE)
        self.store.transition_commitment(comm.id, CommitmentStatus.FULFILLED)
        self.store.record_waiting_followup(wait.id, next_follow_up_date="2026-12-17")
        self.store.transition_waiting_item(wait.id, WaitingStatus.RESOLVED)
        self.store.transition_blocker(blk.id, BlockerStatus.ESCALATED)
        self.store.transition_blocker(blk.id, BlockerStatus.RESOLVED)
        self.store.update_risk(risk.id, status=RiskStatus.MITIGATING)
        self.store.update_workflow_run(run.id, status=WorkflowRunStatus.COMPLETED)
        self.store.update_responsibility(resp.id, status=ResponsibilityStatus.COMPLETED)

        # Invalid transitions must raise DomainValidationError
        with self.assertRaises(DomainValidationError):
            self.store.transition_commitment(comm.id, CommitmentStatus.CANCELLED)
        with self.assertRaises(DomainValidationError):
            self.store.transition_waiting_item(wait.id, WaitingStatus.OPEN)
        with self.assertRaises(DomainValidationError):
            self.store.update_workflow_run(run.id, status=WorkflowRunStatus.SKIPPED)

    def test_carry_forward_and_daily_snapshot_calculations(self) -> None:
        old_resp = self.store.create_responsibility("Old unattended area")
        self.clock.advance(timedelta(days=10))
        fresh_resp = self.store.create_responsibility("Active area", next_action="Run tests")

        yesterday_obj = self.store.create_objective("Finish validation report", "2026-12-24")
        self.store.create_commitment("Send update", "PM", due_date="2026-12-20")
        self.store.create_commitment("Review RFC", "Staff Eng", due_date="2026-12-25")
        self.store.create_waiting_item("Access token", "Security", follow_up_date="2026-12-25")

        snap = self.store.daily_snapshot(date(2026, 12, 25), stale_days=7)
        self.assertEqual([r.id for r in snap.stale_responsibilities], [old_resp.id])
        self.assertIn(fresh_resp.id, [r.id for r in snap.active_responsibilities])
        self.assertEqual([o.id for o in snap.unfinished_previous_objectives], [yesterday_obj.id])
        self.assertEqual(len(snap.overdue_commitments), 1)
        self.assertEqual(len(snap.due_today_commitments), 1)
        self.assertEqual(len(snap.waiting_needing_followup), 1)

        carried = self.store.carry_forward_objective(yesterday_obj.id, "2026-12-25")
        self.assertEqual(self.store.get_objective(yesterday_obj.id).status, ObjectiveStatus.CARRIED_FORWARD)
        self.assertEqual(carried.carried_from_id, yesterday_obj.id)
        self.assertEqual(carried.target_date, "2026-12-25")

    def test_reflection_max_three_adjustments_and_vague_objective_hint(self) -> None:
        with self.assertRaises(DomainValidationError):
            self.store.create_reflection(
                ReflectionPeriod.WEEKLY,
                "2026-12-07",
                "2026-12-11",
                "Observations",
                adjustments=("One", "Two", "Three", "Four"),
            )
        self.assertIsNotNone(objective_outcome_hint("Work on database migration"))
        self.assertIsNone(objective_outcome_hint("Verify migration lag and document findings"))

    def test_export_and_backup(self) -> None:
        self.store.create_responsibility("Reliability")
        exported = self.store.export_data()
        self.assertEqual(exported["schema_version"], 1)
        self.assertEqual(len(exported["tables"]["responsibilities"]), 1)

        backup_path = self.ws_work.backups_dir / "work-test.db"
        self.store.backup_to(backup_path)
        self.assertTrue(backup_path.is_file())
        restored = WorkspaceStore(backup_path, clock=self.clock)
        self.assertEqual(len(restored.list_responsibilities()), 1)


if __name__ == "__main__":
    unittest.main()
