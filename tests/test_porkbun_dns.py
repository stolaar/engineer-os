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


helper = load_module(SKILLS / "porkbun-dns" / "scripts" / "porkbun_dns.py", "porkbun_dns_under_test")
credentials = load_module(SKILLS / "porkbun-dns" / "scripts" / "credentials.py", "porkbun_credentials_under_test")

API_KEY = "pk1_super_s3cret_api_key"
SECRET_KEY = "sk1_super_s3cret_secret_key"


def rejects(*arguments: str) -> str:
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr), unittest.TestCase().assertRaises(SystemExit):
        helper.parse_args(list(arguments))
    return stderr.getvalue()


class FakeResponse:
    def __init__(self, body: dict) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def read(self) -> bytes:
        return self._raw


class ValidationTest(unittest.TestCase):
    def test_domain_and_subdomain_normalization(self) -> None:
        self.assertEqual(helper.normalize_domain("Example.COM."), "example.com")
        self.assertEqual(helper.normalize_subdomain("", "example.com"), "")
        self.assertEqual(helper.normalize_subdomain("@", "example.com"), "")
        self.assertEqual(helper.normalize_subdomain("example.com", "example.com"), "")
        self.assertEqual(helper.normalize_subdomain("app.example.com.", "example.com"), "app")
        self.assertEqual(helper.normalize_subdomain("*.staging", "example.com"), "*.staging")
        self.assertEqual(helper.normalize_subdomain("_acme-challenge.app", "example.com"), "_acme-challenge.app")

    def test_rejects_invalid_domains_subdomains_and_content(self) -> None:
        for bad_domain in ("", "localhost", "-bad.com", "bad domain.com"):
            with self.assertRaises(ValueError):
                helper.normalize_domain(bad_domain)

        with self.assertRaisesRegex(ValueError, "leftmost label"):
            helper.normalize_subdomain("sub.*", "example.com")

        with self.assertRaisesRegex(ValueError, "valid IPv4"):
            helper.validate_content("A", "999.0.0.1")

        with self.assertRaisesRegex(ValueError, "valid IPv6"):
            helper.validate_content("AAAA", "not-an-ipv6")

        with self.assertRaisesRegex(ValueError, "ttl must be between"):
            helper.validate_ttl(300)

        self.assertIn("target must be", rejects("--target", "badtarget", "ping"))
        self.assertIn("--timeout", rejects("--target", "personal.porkbun", "--timeout", "999", "ping"))


class ApiOperationsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.creds_path = Path(self.tmp.name) / "credentials.toml"
        self.write_creds()
        patcher = mock.patch.dict(os.environ, {credentials.PRIMARY_PATH_VARIABLE: str(self.creds_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_creds(self, extra: str = "") -> None:
        self.creds_path.write_text(
            f'[personal.porkbun]\napi_key = "{API_KEY}"\nsecret_api_key = "{SECRET_KEY}"\n{extra}',
            encoding="utf-8",
        )
        self.creds_path.chmod(0o600)

    def test_ping_and_domains(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_urlopen(request, timeout=None):
            body = json.loads(request.data.decode("utf-8"))
            calls.append((request.full_url, body))
            if request.full_url.endswith("/ping"):
                return FakeResponse({"status": "SUCCESS", "yourIp": "203.0.113.5"})
            return FakeResponse({
                "status": "SUCCESS",
                "domains": [
                    {"domain": "example.com", "status": "ACTIVE", "tld": "com"},
                    {"domain": "other.org", "status": "ACTIVE", "tld": "org"},
                ],
            })

        self.write_creds('allowed_domains = "example.com"\n')
        with mock.patch.object(helper, "urlopen", side_effect=fake_urlopen):
            ping = helper.cmd_ping("personal", "porkbun", 15.0)
            domains = helper.cmd_domains("personal", "porkbun", 0, 15.0)

        self.assertEqual(ping["your_ip"], "203.0.113.5")
        self.assertEqual(domains["count"], 1)
        self.assertEqual(domains["domains"][0]["domain"], "example.com")
        self.assertTrue(calls[0][0].startswith(helper.API_BASE))

    def test_allowed_domains_blocks_unauthorized_domain(self) -> None:
        self.write_creds('allowed_domains = "example.com"\n')
        with self.assertRaisesRegex(helper.PorkbunError, "not in allowed_domains"):
            helper.cmd_list("personal", "porkbun", "forbidden.org", None, None, 15.0)

    def test_create_dry_run_makes_no_network_calls(self) -> None:
        with mock.patch.object(helper, "urlopen", side_effect=AssertionError("must not call network")):
            res = helper.cmd_create(
                "personal",
                "porkbun",
                "example.com",
                "app",
                "A",
                "203.0.113.10",
                600,
                None,
                None,
                dry_run=True,
                timeout=15.0,
            )
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["fqdn"], "app.example.com")
        self.assertEqual(res["endpoint"], "/dns/create/example.com")
        self.assertNotIn("apikey", res["payload"])

    def test_upsert_create_unchanged_edit_and_multiple_guard(self) -> None:
        # 1. Create when missing
        with mock.patch.object(
            helper,
            "urlopen",
            side_effect=[
                FakeResponse({"status": "SUCCESS", "records": []}),
                FakeResponse({"status": "SUCCESS", "id": "101"}),
            ],
        ):
            r_create = helper.cmd_upsert(
                "personal", "porkbun", "example.com", "api", "A", "203.0.113.10", 600, None, None, False, 15.0
            )
        self.assertEqual(r_create["action"], "create")
        self.assertEqual(r_create["id"], "101")

        # 2. Unchanged when identical
        existing = [{"id": "101", "name": "api.example.com", "type": "A", "content": "203.0.113.10", "ttl": "600"}]
        with mock.patch.object(helper, "urlopen", side_effect=[FakeResponse({"status": "SUCCESS", "records": existing})]):
            r_same = helper.cmd_upsert(
                "personal", "porkbun", "example.com", "api", "A", "203.0.113.10", 600, None, None, False, 15.0
            )
        self.assertEqual(r_same["action"], "unchanged")

        # 3. Edit when content differs
        with mock.patch.object(
            helper,
            "urlopen",
            side_effect=[
                FakeResponse({"status": "SUCCESS", "records": existing}),
                FakeResponse({"status": "SUCCESS"}),
            ],
        ):
            r_edit = helper.cmd_upsert(
                "personal", "porkbun", "example.com", "api", "A", "203.0.113.20", 600, None, None, False, 15.0
            )
        self.assertEqual(r_edit["action"], "edit")
        self.assertEqual(r_edit["id"], "101")

        # 4. Refuse when multiple matching records exist
        dups = [
            {"id": "101", "name": "api.example.com", "type": "A", "content": "203.0.113.10", "ttl": "600"},
            {"id": "102", "name": "api.example.com", "type": "A", "content": "203.0.113.11", "ttl": "600"},
        ]
        with mock.patch.object(helper, "urlopen", side_effect=[FakeResponse({"status": "SUCCESS", "records": dups})]):
            with self.assertRaisesRegex(helper.PorkbunError, "2 existing records found"):
                helper.cmd_upsert(
                    "personal", "porkbun", "example.com", "api", "A", "203.0.113.20", 600, None, None, False, 15.0
                )

    def test_edit_and_delete_by_name_type_and_id(self) -> None:
        urls: list[str] = []

        def fake_urlopen(request, timeout=None):
            urls.append(request.full_url)
            return FakeResponse({"status": "SUCCESS"})

        with mock.patch.object(helper, "urlopen", side_effect=fake_urlopen):
            helper.cmd_edit(
                "personal", "porkbun", "example.com", None, True, "app", "A", "203.0.113.30", 600, None, None, False, 15.0
            )
            helper.cmd_delete(
                "personal", "porkbun", "example.com", "555", False, "", None, False, 15.0
            )
            helper.cmd_delete(
                "personal", "porkbun", "example.com", None, True, "app", "A", False, 15.0
            )

        self.assertEqual(urls[0], f"{helper.API_BASE}/dns/editByNameType/example.com/A/app")
        self.assertEqual(urls[1], f"{helper.API_BASE}/dns/delete/example.com/555")
        self.assertEqual(urls[2], f"{helper.API_BASE}/dns/deleteByNameType/example.com/A/app")

    def test_errors_never_leak_api_keys(self) -> None:
        err = HTTPError(
            f"{helper.API_BASE}/ping",
            403,
            "Forbidden",
            {},
            io.BytesIO(f'{{"status": "ERROR", "message": "Bad key {API_KEY} / {SECRET_KEY}"}}'.encode()),
        )
        with mock.patch.object(helper, "urlopen", side_effect=err):
            with self.assertRaises(helper.PorkbunError) as raised:
                helper.cmd_ping("personal", "porkbun", 15.0)
        self.assertNotIn(API_KEY, str(raised.exception))
        self.assertNotIn(SECRET_KEY, str(raised.exception))

    def test_cli_main_list(self) -> None:
        records = [
            {"id": "1", "name": "app.example.com", "type": "A", "content": "203.0.113.10", "ttl": "600"},
            {"id": "2", "name": "example.com", "type": "TXT", "content": "v=spf1 -all", "ttl": "600"},
        ]
        stdout = io.StringIO()
        with (
            mock.patch.object(helper, "urlopen", return_value=FakeResponse({"status": "SUCCESS", "records": records})),
            contextlib.redirect_stdout(stdout),
        ):
            code = helper.main([
                "--target", "personal.porkbun",
                "list", "--domain", "example.com", "--subdomain", "app", "--type", "A",
            ])
        self.assertEqual(code, 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["records"][0]["id"], "1")


if __name__ == "__main__":
    unittest.main()
