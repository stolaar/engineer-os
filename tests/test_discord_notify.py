from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

from tests.support import SKILLS, load_module


helper = load_module(SKILLS / "discord-notify" / "scripts" / "discord_notify.py", "discord_notify_under_test")
credentials = load_module(SKILLS / "discord-notify" / "scripts" / "credentials.py", "discord_credentials_under_test")

WEBHOOK_URL = "https://discord.com/api/webhooks/1234567890/super-s3cret-token"


def rejects(*arguments: str) -> str:
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr), unittest.TestCase().assertRaises(SystemExit):
        helper.parse_args(list(arguments))
    return stderr.getvalue()


class ParseArgsTest(unittest.TestCase):
    def test_valid_target_and_message(self) -> None:
        args = helper.parse_args(["--target", "work.discord", "--message", "Hello"])
        self.assertEqual(args.target, ("work", "discord"))
        self.assertEqual(args.message, "Hello")
        self.assertEqual(args.file_server_url, "http://localhost:3901")
        self.assertFalse(args.dry_run)

    def test_custom_and_disabled_file_server_url(self) -> None:
        custom = helper.parse_args(
            ["--target", "work.discord", "--message", "Hello", "--file-server-url", "https://reports.local:8443/state/"]
        )
        self.assertEqual(custom.file_server_url, "https://reports.local:8443/state")

        disabled = helper.parse_args(
            ["--target", "work.discord", "--message", "Hello", "--file-server-url", ""]
        )
        self.assertEqual(disabled.file_server_url, "")

    def test_rejects_invalid_file_server_url(self) -> None:
        for bad in ("ftp://localhost:3901", "localhost:3901", "http://localhost:3901?x=1", "http://localhost:3901#frag"):
            self.assertIn("--file-server-url", rejects("--target", "work.discord", "--message", "Hi", "--file-server-url", bad))

    def test_supports_hyphen_and_underscore_targets(self) -> None:
        args = helper.parse_args(["--target", "pr-reviews.discord_main", "--message", "Summary"])
        self.assertEqual(args.target, ("pr-reviews", "discord_main"))

    def test_rejects_malformed_targets(self) -> None:
        for bad in ("work", "work.discord.extra", ".discord", "work.", "work.dis cord"):
            self.assertIn("target must be", rejects("--target", bad, "--message", "Hi"))

    def test_rejects_empty_message(self) -> None:
        self.assertIn("empty", rejects("--target", "work.discord", "--message", "   \n  "))

    def test_reads_message_from_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "briefing.md"
            path.write_text("**Daily Briefing**\n- Item 1", encoding="utf-8")
            args = helper.parse_args(["--target", "work.discord", "--message-file", str(path)])
            self.assertEqual(args.message, "**Daily Briefing**\n- Item 1")

    def test_timeout_is_bounded(self) -> None:
        self.assertIn("--timeout", rejects("--target", "work.discord", "--message", "Hi", "--timeout", "999"))


class SplitMessageTest(unittest.TestCase):
    def test_short_message_is_single_chunk(self) -> None:
        self.assertEqual(helper.split_message("hello world", limit=50), ["hello world"])

    def test_splits_preferring_paragraphs_then_lines_then_spaces(self) -> None:
        text = "First paragraph.\n\nSecond paragraph is here."
        chunks = helper.split_message(text, limit=25)
        self.assertEqual(chunks, ["First paragraph.", "Second paragraph is here."])

    def test_hard_splits_token_longer_than_limit(self) -> None:
        chunks = helper.split_message("a" * 25, limit=10)
        self.assertEqual(chunks, ["a" * 10, "a" * 10, "a" * 5])

    def test_rejects_message_exceeding_max_chunks(self) -> None:
        too_long = "x" * (helper.MAX_CHUNKS * 10 + 1)
        with self.assertRaisesRegex(ValueError, "exceeding the limit"):
            helper.split_message(too_long, limit=10)


class WebhookValidationTest(unittest.TestCase):
    def test_accepts_official_discord_webhook_urls(self) -> None:
        self.assertEqual(helper.validate_webhook_url(WEBHOOK_URL), WEBHOOK_URL)
        canary = "https://canary.discord.com/api/webhooks/1/tok"
        self.assertEqual(helper.validate_webhook_url(canary), canary)

    def test_rejects_non_discord_or_http_urls(self) -> None:
        for bad in (
            "http://discord.com/api/webhooks/1/tok",
            "https://example.com/api/webhooks/1/tok",
            "https://discord.com/api/v10/channels/1/messages",
        ):
            with self.assertRaisesRegex(ValueError, "HTTPS Discord webhook URL"):
                helper.validate_webhook_url(bad)


class PostChunksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.creds_path = Path(self.directory.name) / "credentials.toml"
        self.creds_path.write_text(
            f'[work.discord]\nwebhook_url = "{WEBHOOK_URL}"\nusername = "Briefing Bot"\n',
            encoding="utf-8",
        )
        self.creds_path.chmod(0o600)
        patcher = mock.patch.dict(os.environ, {credentials.PATH_VARIABLE: str(self.creds_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_posts_chunks_with_disabled_mentions_and_optional_username(self) -> None:
        captured: list[tuple[str, dict]] = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self) -> bytes:
                return b""

        def fake_urlopen(request, timeout=None):
            captured.append((request.full_url, json.loads(request.data.decode("utf-8"))))
            return FakeResponse()

        with mock.patch.object(helper, "urlopen", side_effect=fake_urlopen):
            sent = helper.post_chunks("work", "discord", ["part 1", "part 2"], None, 15.0)

        self.assertEqual(sent, 2)
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0][0], WEBHOOK_URL)
        self.assertEqual(
            captured[0][1],
            {
                "content": "part 1",
                "allowed_mentions": {"parse": []},
                "username": "Briefing Bot",
            },
        )

    def test_mentions_user_only_in_first_chunk_when_asked(self) -> None:
        self.creds_path.write_text(
            f'[work.discord]\nwebhook_url = "{WEBHOOK_URL}"\nuser_id = "123456789012"\n',
            encoding="utf-8",
        )
        captured: list[dict] = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self) -> bytes:
                return b""

        def fake_urlopen(request, timeout=None):
            captured.append(json.loads(request.data.decode("utf-8")))
            return FakeResponse()

        with mock.patch.object(helper, "urlopen", side_effect=fake_urlopen):
            helper.post_chunks("work", "discord", ["one"], None, 15.0)
            helper.post_chunks("work", "discord", ["first", "second"], None, 15.0, mention_user=True)

        self.assertEqual(captured[0], {"content": "one", "allowed_mentions": {"parse": []}})
        self.assertEqual(
            captured[1],
            {"content": "<@123456789012> first", "allowed_mentions": {"parse": [], "users": ["123456789012"]}},
        )
        self.assertEqual(captured[2], {"content": "second", "allowed_mentions": {"parse": []}})

    def test_rejects_non_numeric_user_id(self) -> None:
        with self.assertRaisesRegex(ValueError, "numeric Discord user id"):
            helper.build_payload("hi", mention_user_id="everyone")

    def test_http_error_never_leaks_webhook_url(self) -> None:
        error = HTTPError(WEBHOOK_URL, 401, "Unauthorized", {}, io.BytesIO(b'{"message": "Invalid Webhook Token"}'))
        with mock.patch.object(helper, "urlopen", side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                helper.post_chunks("work", "discord", ["hello"], None, 15.0)
        self.assertIn("HTTP 401", str(raised.exception))
        self.assertNotIn("super-s3cret-token", str(raised.exception))


class RewriteStatePathsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.state_dir = Path("/home/user/.local/state")

    def test_rewrites_plain_absolute_state_path_with_default_server(self) -> None:
        text = "Report ready: /home/user/.local/state/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html"
        rewritten, count = helper.rewrite_state_paths(text, state_dir=self.state_dir)
        self.assertEqual(count, 1)
        self.assertEqual(
            rewritten,
            "Report ready: http://localhost:3901/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html",
        )

    def test_rewrites_backtick_wrapped_path_to_clickable_link(self) -> None:
        text = "See `/home/user/.local/state/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html`."
        rewritten, count = helper.rewrite_state_paths(text, state_dir=self.state_dir)
        self.assertEqual(count, 1)
        self.assertEqual(
            rewritten,
            "See http://localhost:3901/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html.",
        )

    def test_rewrites_file_uri_and_markdown_links(self) -> None:
        text = (
            "[ABC-123](file:///home/user/.local/state/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html) "
            "and [Direct](/home/user/.local/state/pr-review-tracker/reviews/ABC-123/index.html)"
        )
        rewritten, count = helper.rewrite_state_paths(text, state_dir=self.state_dir)
        self.assertEqual(count, 2)
        self.assertEqual(
            rewritten,
            "[ABC-123](http://localhost:3901/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html) "
            "and [Direct](http://localhost:3901/pr-review-tracker/reviews/ABC-123/index.html)",
        )

    def test_rewrites_tilde_and_dollar_home_shorthand_and_custom_base_url(self) -> None:
        home_state = Path.home() / ".local" / "state"
        text = "A: ~/.local/state/reports/a.html, B: $HOME/.local/state/reports/b.html!"
        rewritten, count = helper.rewrite_state_paths(
            text,
            file_server_url="https://files.example.com:9000/root/",
            state_dir=home_state,
        )
        self.assertEqual(count, 2)
        self.assertEqual(
            rewritten,
            "A: https://files.example.com:9000/root/reports/a.html, "
            "B: https://files.example.com:9000/root/reports/b.html!",
        )

    def test_leaves_other_urls_traversal_and_disabled_mode_untouched(self) -> None:
        existing_url = "https://example.com/home/user/.local/state/foo.html"
        self.assertEqual(helper.rewrite_state_paths(existing_url, state_dir=self.state_dir), (existing_url, 0))

        traversal = "/home/user/.local/state/../../etc/passwd"
        self.assertEqual(helper.rewrite_state_paths(traversal, state_dir=self.state_dir), (traversal, 0))

        plain = "/home/user/.local/state/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html"
        self.assertEqual(helper.rewrite_state_paths(plain, file_server_url="", state_dir=self.state_dir), (plain, 0))


class MainIntegrationTest(unittest.TestCase):
    def test_main_rewrites_links_before_posting(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            creds_path = Path(directory) / "credentials.toml"
            creds_path.write_text(f'[work.discord]\nwebhook_url = "{WEBHOOK_URL}"\n', encoding="utf-8")
            creds_path.chmod(0o600)

            posted: list[str] = []

            class FakeResponse:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def read(self) -> bytes:
                    return b""

            def fake_urlopen(request, timeout=None):
                posted.append(json.loads(request.data.decode("utf-8"))["content"])
                return FakeResponse()

            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {credentials.PATH_VARIABLE: str(creds_path)}),
                mock.patch.object(helper, "urlopen", side_effect=fake_urlopen),
                contextlib.redirect_stdout(stdout),
            ):
                exit_code = helper.main(
                    [
                        "--target",
                        "work.discord",
                        "--state-dir",
                        "/home/user/.local/state",
                        "--message",
                        "Review: /home/user/.local/state/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html",
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertEqual(
                posted,
                ["Review: http://localhost:3901/pr-review-tracker/reviews/ABC-123/20261211T080105Z.html"],
            )
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["links_rewritten"], 1)
            self.assertEqual(report["file_server_url"], "http://localhost:3901")


if __name__ == "__main__":
    unittest.main()
