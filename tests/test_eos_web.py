from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.cli import build_parser  # noqa: E402
from engineer_os.config import ConfigError, WorkspaceConfig  # noqa: E402
from engineer_os.domain.models import BlockerStatus, CommitmentStatus, ObjectiveStatus, Priority  # noqa: E402
from engineer_os.paths import AppPaths  # noqa: E402
from engineer_os.scheduling.clock import FakeClock  # noqa: E402
from engineer_os.storage.sqlite_store import WorkspaceStore  # noqa: E402
from engineer_os.web.graph_data import build_workspace_graph  # noqa: E402
from engineer_os.web.server import STATIC_DIR, create_dashboard_server  # noqa: E402


class WebGraphDataAndServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock(datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc))
        self.paths = AppPaths.from_env({"ENGINEER_OS_HOME": self.tmp.name})
        self.ws = self.paths.workspace("work")
        self.ws.ensure_layout()
        self.cfg = WorkspaceConfig.create_default("work", timezone_name="UTC", provider="none")
        self.store = WorkspaceStore(self.ws.db_file, clock=self.clock)

    def test_build_workspace_graph_extracts_entities_people_carry_chains_and_flows(self) -> None:
        resp = self.store.create_responsibility("ClickHouse reliability", priority=Priority.HIGH)
        proj = self.store.create_project("Shadow mode rollout", responsibility_id=resp.id, priority=Priority.HIGH)
        obj1 = self.store.create_objective("Validate p95 query latency", "2026-12-16", project_id=proj.id)
        obj2 = self.store.carry_forward_objective(obj1.id, "2026-12-17")
        self.store.transition_objective(obj2.id, ObjectiveStatus.COMPLETED)

        comm = self.store.create_commitment(
            "Share migration summary",
            "Alex",
            due_date="2026-12-17",
            project_id=proj.id,
        )
        self.store.transition_commitment(comm.id, CommitmentStatus.FULFILLED)

        wait = self.store.create_waiting_item(
            "Staging quota approval",
            "Infra Team",
            follow_up_date="2026-12-17",
            project_id=proj.id,
        )
        blk = self.store.create_blocker(
            "CI runner flakiness",
            owner_or_escalation="Platform Eng",
            objective_id=obj2.id,
        )
        self.store.transition_blocker(blk.id, BlockerStatus.ESCALATED)

        payload = build_workspace_graph(
            self.store,
            self.cfg,
            today=date(2026, 12, 17),
            available_workspaces=["work"],
        )

        self.assertEqual(payload["workspace"]["name"], "work")
        node_ids = {n["id"] for n in payload["nodes"]}
        self.assertIn(resp.id, node_ids)
        self.assertIn(proj.id, node_ids)
        self.assertIn(obj1.id, node_ids)
        self.assertIn(obj2.id, node_ids)
        self.assertIn(comm.id, node_ids)
        self.assertIn(wait.id, node_ids)
        self.assertIn(blk.id, node_ids)

        # Deduplicated person/stakeholder nodes
        self.assertEqual(payload["summary"]["people"], ["Alex", "Infra Team", "Platform Eng"])
        self.assertIn("person:alex", node_ids)

        # Directed edges include carry-forward chain, blocking edge, and person edges
        edge_triples = {(e["source"], e["target"], e["kind"]) for e in payload["edges"]}
        self.assertIn((proj.id, resp.id, "responsibility"), edge_triples)
        self.assertIn((obj1.id, obj2.id, "carried_from"), edge_triples)
        self.assertIn((comm.id, "person:alex", "promised_to"), edge_triples)
        self.assertIn((wait.id, "person:infra-team", "waiting_on"), edge_triples)
        self.assertIn((blk.id, obj2.id, "blocks"), edge_triples)
        self.assertIn((blk.id, "person:platform-eng", "escalated_to"), edge_triples)

        # Lifecycle flow and audit events populated
        self.assertGreater(len(payload["flow"]["links"]), 0)
        self.assertGreater(len(payload["audit_events"]), 0)

    def test_server_rejects_non_loopback_host_and_has_static_assets(self) -> None:
        with self.assertRaises(ConfigError):
            create_dashboard_server(self.paths, "work", host="0.0.0.0", port=8765)

        self.assertTrue((STATIC_DIR / "index.html").is_file())
        self.assertTrue((STATIC_DIR / "styles.css").is_file())
        self.assertTrue((STATIC_DIR / "app.js").is_file())

    def test_cli_web_parser_options(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["web", "--port", "9001", "--no-open"])
        self.assertEqual(args.command, "web")
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 9001)
        self.assertTrue(args.no_open)


if __name__ == "__main__":
    unittest.main()
