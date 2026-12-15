from __future__ import annotations

import base64
import contextlib
import io
import json
import tempfile
import threading
from email.message import Message
import unittest
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tests.support import SKILLS, load_module


renderer = load_module(SKILLS / "review-report" / "scripts" / "render_review.py", "render_review_for_publish_tests")
server_module = load_module(SKILLS / "review-report" / "scripts" / "publish_server.py", "publish_server_under_test")
EXAMPLE_PATH = SKILLS / "review-report" / "references" / "example-review.json"


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FakeBitbucket:
    def __init__(self, fail_with: int | None = None, error: dict[str, object] | None = None) -> None:
        self.requests: list[Request] = []
        self.fail_with = fail_with
        self.error = error or {"message": "line is not part of the diff"}

    def __call__(self, request: Request, timeout: float) -> FakeResponse:
        self.requests.append(request)
        if self.fail_with:
            body = io.BytesIO(json.dumps({"error": self.error}).encode())
            raise HTTPError(request.full_url, self.fail_with, "Bad Request", Message(), body)
        number = len(self.requests)
        payload = {"id": number, "links": {"html": {"href": f"https://bitbucket.org/c/{number}"}}}
        return FakeResponse(json.dumps(payload).encode())


def render_example(directory: Path) -> Path:
    review = renderer.validate_review(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))
    report = directory / "reviews" / "review.html"
    report.parent.mkdir()
    report.write_text(
        renderer.render_html(review, publish_url="http://127.0.0.1:3902", report_path=str(report)),
        encoding="utf-8",
    )
    return report


class PublisherTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.report = render_example(self.root)

    def service(self, fake: FakeBitbucket | None) -> Any:
        client = server_module.BitbucketClient("me@example.com", "secret", opener=fake) if fake else None
        return server_module.PublishService(self.root, client)

    def publish(self, service: Any, *comments: dict[str, str]) -> list[dict[str, Any]]:
        return service.publish({"report": str(self.report), "comments": list(comments)})["results"]

    def test_posts_inline_comment_with_report_location_and_edited_body(self) -> None:
        fake = FakeBitbucket()
        results = self.publish(self.service(fake), {"finding_id": "F2", "body": "  Edited text  "})
        self.assertEqual(results, [{"finding_id": "F2", "status": "posted", "url": "https://bitbucket.org/c/1"}])
        request = fake.requests[0]
        self.assertEqual(
            request.full_url,
            "https://api.bitbucket.org/2.0/repositories/acme/billing-worker/pullrequests/204/comments",
        )
        self.assertEqual(
            json.loads(bytes(request.data or b"")),
            {"content": {"raw": "Edited text"}, "inline": {"path": "src/retry/replay.py", "to": 78}},
        )
        expected_auth = "Basic " + base64.b64encode(b"me@example.com:secret").decode()
        self.assertEqual(request.get_header("Authorization"), expected_auth)

    def test_never_posts_the_same_finding_twice_and_reports_status(self) -> None:
        fake = FakeBitbucket()
        service = self.service(fake)
        self.publish(service, {"finding_id": "F1", "body": "Once"})
        again = self.publish(service, {"finding_id": "F1", "body": "Twice"})
        self.assertEqual(again[0]["status"], "already_posted")
        self.assertEqual(len(fake.requests), 1)
        status = service.status({"report": str(self.report)})
        self.assertEqual(status["posted"]["F1"]["body"], "Once")
        self.assertEqual(status["posted"]["F1"]["url"], "https://bitbucket.org/c/1")

    def test_reports_bitbucket_errors_per_comment(self) -> None:
        results = self.publish(self.service(FakeBitbucket(fail_with=400)), {"finding_id": "F1", "body": "x"})
        self.assertEqual(results[0]["status"], "failed")
        self.assertIn("HTTP 400: line is not part of the diff", results[0]["error"])
        self.assertFalse(server_module.ledger_path(self.report).exists())

    def test_reports_required_and_granted_scopes(self) -> None:
        fake = FakeBitbucket(
            fail_with=403,
            error={
                "message": "Your credentials lack one or more required privilege scopes.",
                "detail": {"required": ["write:pullrequest:bitbucket"], "granted": ["read:pullrequest:bitbucket"]},
            },
        )
        results = self.publish(self.service(fake), {"finding_id": "F1", "body": "x"})
        self.assertIn(
            "required privilege scopes. (required: write:pullrequest:bitbucket; granted: read:pullrequest:bitbucket)",
            results[0]["error"],
        )

    def test_rejects_unknown_repeated_or_empty_comments(self) -> None:
        service = self.service(FakeBitbucket())
        for comments, message in [
            ([], "non-empty list"),
            ([{"finding_id": "F99", "body": "x"}], "not a finding of this report"),
            ([{"finding_id": "F1", "body": "x"}, {"finding_id": "F1", "body": "y"}], "repeated"),
            ([{"finding_id": "F1", "body": "   "}], "non-empty string"),
        ]:
            with self.assertRaisesRegex(server_module.RequestError, message):
                service.publish({"report": str(self.report), "comments": comments})

    def test_only_publishes_reports_inside_the_reports_dir(self) -> None:
        service = server_module.PublishService(self.root / "elsewhere", None)
        (self.root / "elsewhere").mkdir()
        for report, message in [
            (str(self.report), "outside the reports directory"),
            (str(self.root / "elsewhere" / ".." / "reviews" / "review.html"), "outside the reports directory"),
            ("reviews/review.html", "absolute path"),
            (str(self.root / "elsewhere" / "missing.html"), "does not exist"),
        ]:
            with self.assertRaisesRegex(server_module.RequestError, message):
                service.status({"report": report})

    def test_dry_run_posts_nothing(self) -> None:
        results = self.publish(self.service(None), {"finding_id": "F1", "body": "x"})
        self.assertEqual(results, [{"finding_id": "F1", "status": "dry_run", "error": None}])
        self.assertFalse(server_module.ledger_path(self.report).exists())

    def test_rejects_non_bitbucket_pull_request_urls(self) -> None:
        with self.assertRaisesRegex(server_module.PublishError, "Bitbucket Cloud URL"):
            server_module.parse_pr_url("https://evil.example/acme/repo/pull-requests/1")


class ServerTest(unittest.TestCase):
    ORIGIN = "http://localhost:3901"

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.report = render_example(root)
        args = server_module.parse_args(["--dry-run", "--port", "0", "--reports-dir", str(root)])
        self.server, self.info = server_module.build_server(args)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method: str, path: str, headers: dict[str, str], body: Any = None) -> tuple[int, Any, Any]:
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f'{self.info["url"]}{path}', data=data, method=method, headers=headers)
        try:
            with urlopen(request) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None, response.headers
        except HTTPError as error:
            return error.code, json.loads(error.read()), error.headers

    def trusted(self, origin: str | None = None) -> dict[str, str]:
        return {"Content-Type": "application/json", "X-Review-Publish": "1", "Origin": origin or self.ORIGIN}

    def test_health_and_publish_from_allowed_origin(self) -> None:
        status, payload, headers = self.call("GET", "/api/health", self.trusted())
        self.assertEqual((status, payload["dry_run"]), (200, True))
        self.assertEqual(headers["Access-Control-Allow-Origin"], self.ORIGIN)
        body = {"report": str(self.report), "comments": [{"finding_id": "F1", "body": "x"}]}
        status, payload, _ = self.call("POST", "/api/publish", self.trusted(), body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["results"][0]["status"], "dry_run")

    def test_preflight_allows_only_configured_origins(self) -> None:
        status, _, headers = self.call("OPTIONS", "/api/publish", {"Origin": self.ORIGIN})
        self.assertEqual(status, 204)
        self.assertIn("X-Review-Publish", headers["Access-Control-Allow-Headers"])
        self.assertEqual(headers["Access-Control-Allow-Private-Network"], "true")
        self.assertEqual(self.call("OPTIONS", "/api/publish", {"Origin": "https://evil.example"})[0], 403)

    def test_rejects_foreign_null_or_missing_origin_and_missing_header(self) -> None:
        body = {"report": str(self.report), "comments": [{"finding_id": "F1", "body": "x"}]}
        self.assertEqual(self.call("POST", "/api/publish", self.trusted("https://evil.example"), body)[0], 403)
        self.assertEqual(self.call("POST", "/api/publish", self.trusted("null"), body)[0], 403)
        no_origin = {"Content-Type": "application/json", "X-Review-Publish": "1"}
        self.assertEqual(self.call("POST", "/api/publish", no_origin, body)[0], 403)
        no_header = {"Content-Type": "application/json", "Origin": self.ORIGIN}
        self.assertEqual(self.call("POST", "/api/publish", no_header, body)[0], 403)

    def test_bad_requests_return_400(self) -> None:
        status, payload, _ = self.call("POST", "/api/status", self.trusted(), {"report": "/etc/passwd"})
        self.assertEqual(status, 400)
        self.assertIn("outside the reports directory", payload["error"])


class CliTest(unittest.TestCase):
    def test_requires_target_unless_dry_run(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            server_module.parse_args([])

    def test_rejects_origins_with_paths(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            server_module.parse_args(["--dry-run", "--allow-origin", "http://localhost:3901/reports"])

    def test_rejects_reports_without_publish_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "old.html"
            report.write_text("<html></html>", encoding="utf-8")
            with self.assertRaisesRegex(server_module.RequestError, "re-render"):
                server_module.load_report_data(report)


if __name__ == "__main__":
    unittest.main()
