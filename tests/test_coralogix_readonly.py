from __future__ import annotations

import contextlib
import io
import unittest

from tests.support import SKILLS, load_module


helper = load_module(SKILLS / "coralogix-readonly" / "scripts" / "coralogix_readonly.py", "coralogix_readonly_under_test")

WINDOW = ["--start", "2026-11-25T09:00:00Z", "--end", "2026-11-25T10:00:00Z"]


def parse(*arguments: str):
    return helper.parse_args(["--env", "dev", *WINDOW, *arguments])


def rejects(*arguments: str) -> str:
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr), unittest.TestCase().assertRaises(SystemExit):
        helper.parse_args(["--env", "dev", *arguments])
    return stderr.getvalue()


class QueryEndpointTest(unittest.TestCase):
    def test_appends_the_query_path(self) -> None:
        self.assertEqual(
            helper.query_endpoint("https://api.coralogix.example/"),
            "https://api.coralogix.example/api/v1/dataprime/query",
        )

    def test_rejects_other_urls(self) -> None:
        for url in (
            "http://api.coralogix.example",
            "https://api.coralogix.example/api/v1/other",
            "https://api.coralogix.example?x=1",
            "not a url",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                helper.query_endpoint(url)


class BuildQueryTest(unittest.TestCase):
    def test_dataprime_gets_a_limit(self) -> None:
        self.assertEqual(
            helper.build_query("dataprime", "source logs | count", [], [], 50),
            "source logs | count | limit 50",
        )

    def test_dataprime_scope(self) -> None:
        query = helper.build_query("dataprime", "aggregate count() as events", ["app"], ["svc-a", "svc-b"], 10)
        self.assertEqual(
            query,
            "source logs | filter ($l.applicationname == 'app') && "
            "($l.subsystemname == 'svc-a' || $l.subsystemname == 'svc-b') | aggregate count() as events | limit 10",
        )

    def test_lucene_scope(self) -> None:
        query = helper.build_query("lucene", 'log.label:"X"', ["app"], [], 10)
        self.assertEqual(query, '($l.applicationname:"app") AND (log.label:"X")')

    def test_scope_values_are_quoted(self) -> None:
        query = helper.build_query("dataprime", "count", ["it's"], [], 1)
        self.assertIn("'it\\'s'", query)


class ParseArgsTest(unittest.TestCase):
    def test_defaults(self) -> None:
        args = parse("--query", "source logs | count")
        self.assertEqual(args.syntax, "dataprime")
        self.assertEqual(args.limit, helper.DEFAULT_LIMIT)

    def test_window_is_bounded(self) -> None:
        message = rejects("--query", "x", "--start", "2026-11-01T00:00:00Z", "--end", "2026-11-25T00:00:00Z")
        self.assertIn("must not exceed", message)

    def test_start_before_end(self) -> None:
        self.assertIn("--start must be before --end", rejects("--query", "x", "--start", "2026-11-25T10:00:00Z", "--end", "2026-11-25T09:00:00Z"))

    def test_limit_is_bounded(self) -> None:
        self.assertIn("--limit", rejects("--query", "x", *WINDOW, "--limit", str(helper.MAX_LIMIT + 1)))

    def test_scoped_dataprime_must_not_repeat_the_source(self) -> None:
        self.assertIn("without its 'source logs' stage", rejects("--query", "source logs | count", *WINDOW, "--subsystem", "svc"))


class ParseResponseTest(unittest.TestCase):
    def test_rows_and_warnings(self) -> None:
        rows, warnings = helper.parse_response([
            '{"queryId": {"queryId": "1"}}',
            '{"warning": {"resultsLimitWarning": {}}}',
            '{"result": {"results": [{"userData": "{\\"events\\": 3}"}]}}',
        ])
        self.assertEqual([helper.user_data(row) for row in rows], [{"events": 3}])
        self.assertEqual(len(warnings), 1)

    def test_error_raises(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "query failed"):
            helper.parse_response(['{"error": {"message": "bad"}}'])


if __name__ == "__main__":
    unittest.main()
