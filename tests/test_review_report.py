from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import ROOT, SKILLS, load_module


helper = load_module(SKILLS / "review-report" / "scripts" / "render_review.py", "render_review_under_test")
EXAMPLE_PATH = SKILLS / "review-report" / "references" / "example-review.json"


def finding(title: str, severity: str = "high", category: str = "confirmed_issue", line: int = 1) -> dict[str, object]:
    return {
        "severity": severity,
        "title": title,
        "category": category,
        "affected": "repo-a",
        "explanation": f"{title} explanation",
        "evidence": f"file.py:{line}",
        "recommended_action": "Fix it",
        "location": {"pr": "repo-a #1", "file": "src/file.py", "line": line},
        "comment": f"Please fix {title}.",
    }


PULL_REQUESTS = [{"repo": "repo-a", "id": 1, "title": "Change"}]


def minimal_payload(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "title": "Minimal integration check",
        "verdict": "pass",
        "summary": "All pull requests integrate cleanly with no regressions.",
    }
    data.update(overrides)
    return data


class ValidationTest(unittest.TestCase):
    def test_example_payload_is_valid(self) -> None:
        raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        validated = helper.validate_review(raw)
        self.assertEqual(validated["ticket"]["key"], "BILL-412")
        self.assertEqual(len(validated["pull_requests"]), 3)
        self.assertEqual(len(validated["requirements"]), 5)
        self.assertEqual(len(validated["findings"]), 3)

    def test_rejects_unknown_top_level_keys(self) -> None:
        with self.assertRaisesRegex(helper.ValidationError, "Unknown top-level keys: extra_field"):
            helper.validate_review(minimal_payload(extra_field=True))

    def test_rejects_missing_required_fields_and_bad_enums(self) -> None:
        with self.assertRaises(helper.ValidationError) as raised:
            helper.validate_review({"title": "", "verdict": "approved", "summary": "   "})
        message = str(raised.exception)
        self.assertIn("review.title", message)
        self.assertIn("review.verdict", message)
        self.assertIn("review.summary", message)

    def test_rejects_unsafe_url_schemes(self) -> None:
        payload = minimal_payload(
            ticket={"key": "ABC-1", "url": "javascript:alert(1)"},
            sources=[{"type": "confluence", "title": "Spec", "url": "data:text/html,bad"}],
        )
        with self.assertRaises(helper.ValidationError) as raised:
            helper.validate_review(payload)
        message = str(raised.exception)
        self.assertIn("ticket.url", message)
        self.assertIn("sources[0].url", message)

    def test_auto_assigns_requirement_ids_and_sorts_findings(self) -> None:
        payload = minimal_payload(
            requirements=[
                {"requirement": "First", "source": "Ticket", "status": "met", "evidence": "PR #1"},
                {"requirement": "Second", "source": "Ticket", "status": "not_met", "evidence": "Missing"},
            ],
            pull_requests=PULL_REQUESTS,
            findings=[
                finding("Minor cleanup", "low", "potential_risk"),
                finding("Possible race", "high", "potential_risk"),
                finding("Confirmed crash", "high", "confirmed_issue"),
                finding("Data loss", "critical", "confirmed_issue"),
            ],
        )
        validated = helper.validate_review(payload)
        self.assertEqual([r["id"] for r in validated["requirements"]], ["R1", "R2"])
        self.assertEqual(
            [f["title"] for f in validated["findings"]],
            ["Data loss", "Confirmed crash", "Possible race", "Minor cleanup"],
        )
        self.assertEqual([f["id"] for f in validated["findings"]], ["F1", "F2", "F3", "F4"])

    def test_findings_require_location_and_comment(self) -> None:
        bare = finding("No location")
        del bare["location"]
        del bare["comment"]
        with self.assertRaises(helper.ValidationError) as raised:
            helper.validate_review(minimal_payload(pull_requests=PULL_REQUESTS, findings=[bare]))
        message = str(raised.exception)
        self.assertIn("findings[0].location: required object", message)
        self.assertIn("findings[0].comment", message)

    def test_rejects_bad_line_numbers_and_unknown_pr(self) -> None:
        bad = finding("Bad location")
        bad["location"] = {"pr": "repo-b #9", "file": "src/file.py", "line": 0, "line_end": -2}
        with self.assertRaises(helper.ValidationError) as raised:
            helper.validate_review(minimal_payload(pull_requests=PULL_REQUESTS, findings=[bad]))
        message = str(raised.exception)
        self.assertIn("findings[0].location.line: required positive integer", message)
        self.assertIn("findings[0].location.line_end", message)
        self.assertIn("must match a reviewed pull request (repo-a #1)", message)


class RenderHtmlTest(unittest.TestCase):
    def test_renders_example_with_no_unresolved_placeholders(self) -> None:
        raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        validated = helper.validate_review(raw)
        rendered = helper.render_html(validated)
        self.assertNotRegex(rendered, re.compile(r"\{\{[A-Z0-9_]+\}\}"))
        self.assertIn("BILL-412", rendered)
        self.assertIn("Changes required", rendered)
        self.assertIn("Consumer crashes on legacy InvoicePaidV2 messages", rendered)
        self.assertIn("Unreadable", rendered)

    def test_escapes_html_and_prevents_placeholder_injection(self) -> None:
        payload = minimal_payload(
            title='<script>alert("xss")</script> {{SUMMARY}}',
            summary="Check <b>bold</b> & \"quotes\" with {{TITLE}}",
            findings=[
                {
                    "severity": "high",
                    "title": "Injection <img src=x onerror=alert(1)>",
                    "category": "confirmed_issue",
                    "affected": ["repo/<bad>"],
                    "explanation": "Raw {{VERDICT_LABEL}} stays literal",
                    "evidence": "<script>evil()</script>",
                    "recommended_action": "Escape & verify",
                    "location": {"pr": "repo/<bad> #1", "file": "a</script><script>x()</script>.py", "line": 3},
                    "comment": "</textarea><script>steal()</script>",
                }
            ],
        )
        rendered = helper.render_html(helper.validate_review(payload))
        self.assertNotIn("<script>x()", rendered)
        self.assertNotIn("<script>steal", rendered)
        self.assertNotIn("</textarea><script>", rendered)
        self.assertNotIn("<script>alert", rendered)
        self.assertNotIn("<script>evil", rendered)
        self.assertNotIn("<img src=x", rendered)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; {{SUMMARY}}", rendered)
        self.assertIn("Raw {{VERDICT_LABEL}} stays literal", rendered)

    def test_minimal_payload_renders_clean_empty_states(self) -> None:
        rendered = helper.render_html(helper.validate_review(minimal_payload()))
        self.assertIn("Integration review (no linked ticket)", rendered)
        self.assertIn("No ticket or specification requirements were recorded", rendered)
        self.assertIn("No confirmed issues or potential risks were identified.", rendered)
        self.assertIn("No out-of-scope changes were detected", rendered)
        self.assertIn("there are no review comments to publish", rendered)

    def test_renders_comment_controls_and_publish_data(self) -> None:
        raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        rendered = helper.render_html(helper.validate_review(raw))
        self.assertIn('data-action="approve" data-finding="F1"', rendered)
        self.assertIn('id="comment-text-F2"', rendered)
        self.assertIn("billing-worker #204 / src/retry/replay.py:78-80", rendered)
        self.assertIn('id="copy-publish"', rendered)
        data_match = re.search(r'<script type="application/json" id="publish-data">(.*?)</script>', rendered, re.S)
        self.assertIsNotNone(data_match)
        data = json.loads(data_match.group(1))
        self.assertEqual(data["ticket"], "BILL-412")
        first = data["comments"][0]
        self.assertEqual(first["finding_id"], "F1")
        self.assertEqual(first["file"], "src/consumers/webhook_handler.py")
        self.assertEqual(first["line"], 42)
        self.assertEqual(first["pull_request"]["url"], "https://bitbucket.org/acme/billing-worker/pull-requests/204")
        self.assertIsNone(data["publish_url"])

    def test_comment_target_links_to_file_and_line_in_pr_diff(self) -> None:
        raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        rendered = helper.render_html(helper.validate_review(raw))
        self.assertIn(
            'href="https://bitbucket.org/acme/billing-worker/pull-requests/204/diff#Lsrc/retry/replay.pyT78"',
            rendered,
        )

    def test_location_url_handles_trailing_paths_and_non_bitbucket_urls(self) -> None:
        location = {"pr": "r #1", "file": "src/a b.py", "line": 7, "line_end": None}
        self.assertEqual(
            helper.location_url("https://bitbucket.org/w/r/pull-requests/1/overview?x=1#top", location),
            "https://bitbucket.org/w/r/pull-requests/1/diff#Lsrc/a%20b.pyT7",
        )
        self.assertEqual(helper.location_url("https://github.com/o/r/pull/1", location), "https://github.com/o/r/pull/1")
        self.assertIsNone(helper.location_url(None, location))

    def test_cli_embeds_publish_url_and_report_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "review.html"
            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = helper.main(["--input", str(EXAMPLE_PATH), "--output", str(output_path)])
            self.assertEqual(exit_code, 0)
            rendered = output_path.read_text(encoding="utf-8")
        data_match = re.search(r'<script type="application/json" id="publish-data">(.*?)</script>', rendered, re.S)
        data = json.loads(data_match.group(1))
        self.assertEqual(data["publish_url"], helper.DEFAULT_PUBLISH_URL)
        self.assertEqual(data["report_path"], str(output_path.resolve()))

    def test_cli_rejects_unsafe_publish_url(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            helper.parse_args(["--input", "-", "--output", "x.html", "--publish-url", "javascript:alert(1)"])


class CliTest(unittest.TestCase):
    def test_writes_html_and_prints_json_summary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "nested" / "review.html"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = helper.main(["--input", str(EXAMPLE_PATH), "--output", str(output_path)])
            self.assertEqual(exit_code, 0)
            self.assertTrue(output_path.is_file())
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["verdict"], "changes_required")
            self.assertEqual(report["requirements"]["met"], 2)
            self.assertEqual(report["findings"]["confirmed_issues"], 2)
            self.assertEqual(report["findings"]["potential_risks"], 1)
            self.assertEqual(report["sources"]["unreadable"], 1)
            self.assertFalse(report["validate_only"])

    def test_validate_only_from_stdin(self) -> None:
        stdout = io.StringIO()
        stdin = io.StringIO(json.dumps(minimal_payload()))
        with mock.patch("sys.stdin", stdin), contextlib.redirect_stdout(stdout):
            exit_code = helper.main(["--input", "-", "--validate-only"])
        self.assertEqual(exit_code, 0)
        report = json.loads(stdout.getvalue())
        self.assertTrue(report["validate_only"])
        self.assertIsNone(report["output"])

    def test_returns_nonzero_on_invalid_input(self) -> None:
        stderr = io.StringIO()
        stdin = io.StringIO("{not valid json")
        with mock.patch("sys.stdin", stdin), contextlib.redirect_stderr(stderr):
            exit_code = helper.main(["--input", "-", "--validate-only"])
        self.assertEqual(exit_code, 1)
        self.assertIn("Invalid JSON input", stderr.getvalue())


class ReviewerProfileTest(unittest.TestCase):
    def test_reviewer_profile_exists_and_references_skill(self) -> None:
        self.assertFalse((ROOT / "agents" / "cross-repo-reviewer.md").exists())
        profile = (ROOT / "agents" / "reviewer.md").read_text(encoding="utf-8")
        self.assertIn("name: reviewer", profile)
        self.assertIn("review-report", profile)
        self.assertIn("render_review.py", profile)


if __name__ == "__main__":
    unittest.main()
