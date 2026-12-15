from __future__ import annotations

import sys
import unittest
from unittest import mock

from tests.support import SKILLS, load_module


helper = load_module(SKILLS / "clickhouse-readonly" / "scripts" / "clickhouse_readonly.py", "clickhouse_readonly_under_test")


def build(*arguments: str) -> str:
    with mock.patch.object(sys, "argv", ["clickhouse_readonly.py", "--env", "dev", *arguments]):
        return helper.build_query(helper.parse_args(), "analytics")


class ValidateTest(unittest.TestCase):
    def test_rejects_system_tables_in_hand_written_queries(self) -> None:
        with self.assertRaisesRegex(ValueError, "forbidden keyword"):
            build("--query", "SELECT * FROM system.query_log LIMIT 10")

    def test_rejects_missing_limit(self) -> None:
        with self.assertRaisesRegex(ValueError, "LIMIT"):
            build("--query", "SELECT 1")


class ExplainTest(unittest.TestCase):
    def test_wraps_a_validated_query(self) -> None:
        self.assertEqual(build("--explain", "plan", "--query", "SELECT 1 LIMIT 1"), "EXPLAIN indexes = 1 SELECT 1 LIMIT 1")
        self.assertEqual(build("--explain", "estimate", "--query", "SELECT 1 LIMIT 1"), "EXPLAIN ESTIMATE SELECT 1 LIMIT 1")

    def test_validates_the_wrapped_query(self) -> None:
        with self.assertRaisesRegex(ValueError, "forbidden keyword"):
            build("--explain", "plan", "--query", "SELECT * FROM system.parts LIMIT 1")

    def test_needs_a_query(self) -> None:
        with self.assertRaisesRegex(ValueError, "--explain needs"):
            build("--explain", "plan", "--list-tables")


class TableAuditTest(unittest.TestCase):
    def test_table_modes_need_a_table(self) -> None:
        for mode in ("--table-stats", "--partition-stats", "--column-stats", "--skip-indices", "--mutations", "--merges"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "--table is required"):
                build(mode)

    def test_table_modes_filter_by_database_and_table(self) -> None:
        for mode in ("--table-stats", "--partition-stats", "--column-stats", "--skip-indices", "--mutations", "--merges"):
            with self.subTest(mode=mode):
                query = build(mode, "--table", "events")
                self.assertIn("'analytics'", query)
                self.assertIn("'events'", query)

    def test_table_name_is_a_literal(self) -> None:
        query = build("--column-stats", "--table", "x' OR 1 = 1 OR '")
        self.assertIn("table = 'x'' OR 1 = 1 OR '''", query)

    def test_merges_can_read_every_replica(self) -> None:
        query = build("--merges", "--table", "events", "--all-replicas")
        self.assertIn("clusterAllReplicas('default', system.merges)", query)


class QueryLogTest(unittest.TestCase):
    def test_defaults(self) -> None:
        query = build("--query-log")
        self.assertIn("FROM system.query_log", query)
        self.assertIn("INTERVAL 24 HOUR", query)
        self.assertIn("type = 'QueryFinish'", query)
        self.assertIn(f"http_user_agent != '{helper.USER_AGENT}'", query)
        self.assertTrue(query.endswith("ORDER BY total_ms DESC LIMIT 20"))

    def test_filters(self) -> None:
        query = build(
            "--query-log", "--table", "events", "--failed", "--query-kind", "Select",
            "--db-user", "reader", "--sort", "read_bytes", "--top", "5", "--since-hours", "6", "--all-replicas",
        )
        self.assertIn("clusterAllReplicas('default', system.query_log)", query)
        self.assertIn("has(tables, 'analytics.events')", query)
        self.assertIn("type IN ('ExceptionBeforeStart', 'ExceptionWhileProcessing')", query)
        self.assertIn("sample_exception", query)
        self.assertIn("query_kind = 'Select'", query)
        self.assertIn("user = 'reader'", query)
        self.assertIn("INTERVAL 6 HOUR", query)
        self.assertTrue(query.endswith("ORDER BY read_bytes_total DESC LIMIT 5"))

    def test_bounds(self) -> None:
        with self.assertRaisesRegex(ValueError, "--since-hours"):
            build("--query-log", "--since-hours", str(helper.MAX_QUERY_LOG_HOURS + 1))
        with self.assertRaisesRegex(ValueError, "--top"):
            build("--query-log", "--top", "0")


if __name__ == "__main__":
    unittest.main()
