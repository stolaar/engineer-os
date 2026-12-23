from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import SKILLS, load_module


helper = load_module(SKILLS / "nginx-config" / "scripts" / "nginx_config.py", "nginx_config_under_test")
EXAMPLE_SPEC_PATH = SKILLS / "nginx-config" / "references" / "example-site.json"


def make_proxy_spec(**overrides) -> dict:
    spec = {
        "name": "app.example.com",
        "server_names": ["app.example.com"],
        "mode": "proxy",
        "upstream": "http://127.0.0.1:8080",
    }
    spec.update(overrides)
    return spec


class SpecValidationAndRenderTest(unittest.TestCase):
    def test_example_spec_validates_and_renders(self) -> None:
        raw = json.loads(EXAMPLE_SPEC_PATH.read_text(encoding="utf-8"))
        spec = helper.validate_spec(raw)
        rendered = helper.render_config(spec)
        self.assertIn("return 301 https://$host$request_uri;", rendered)
        self.assertIn("listen 443 ssl;", rendered)
        self.assertIn("http2 on;", rendered)
        self.assertIn("proxy_pass http://127.0.0.1:8080;", rendered)
        self.assertIn("proxy_set_header Upgrade $http_upgrade;", rendered)
        self.assertIn("location = /healthz {", rendered)
        self.assertIn('Strict-Transport-Security', rendered)

    def test_static_spa_and_redirect_modes(self) -> None:
        static_spec = helper.validate_spec({
            "name": "docs.example.com",
            "server_names": ["docs.example.com"],
            "mode": "static",
            "root": "/var/www/docs",
            "spa": True,
        })
        static_conf = helper.render_config(static_spec)
        self.assertIn("root /var/www/docs;", static_conf)
        self.assertIn("try_files $uri $uri/ /index.html;", static_conf)

        redir_spec = helper.validate_spec({
            "name": "old.example.com",
            "server_names": ["old.example.com"],
            "mode": "redirect",
            "target_url": "https://new.example.com/",
            "redirect_code": 308,
            "preserve_path": True,
        })
        redir_conf = helper.render_config(redir_spec)
        self.assertIn("return 308 https://new.example.com$request_uri;", redir_conf)

    def test_rejects_unknown_keys_and_injection(self) -> None:
        with self.assertRaisesRegex(helper.ConfigError, "unknown top-level keys"):
            helper.validate_spec(make_proxy_spec(extra_key="bad"))

        for bad_name in ("../etc/passwd", "a/b", ".hidden", ""):
            with self.assertRaises(helper.ConfigError):
                helper.validate_site_name(bad_name)

        with self.assertRaisesRegex(helper.ConfigError, "forbidden characters"):
            helper.validate_spec(make_proxy_spec(upstream="http://127.0.0.1:8080;\nserver {}"))

        with self.assertRaisesRegex(helper.ConfigError, "not a valid hostname"):
            helper.validate_spec(make_proxy_spec(server_names=["bad host"]))

        with self.assertRaisesRegex(helper.ConfigError, "at least one of listen_http or tls.enabled"):
            helper.validate_spec(make_proxy_spec(listen_http=False))


class SiteLifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.avail = root / "sites-available"
        self.enabled = root / "sites-enabled"
        self.backups = root / "backups"
        self.avail.mkdir()
        self.enabled.mkdir()

    def test_apply_dry_run_does_not_write(self) -> None:
        spec = helper.validate_spec(make_proxy_spec())
        result = helper.apply_site(
            spec,
            sites_available=self.avail,
            sites_enabled=self.enabled,
            backup_dir=self.backups,
            enable=True,
            dry_run=True,
        )
        self.assertTrue(result["dry_run"])
        self.assertTrue(result["changed"])
        self.assertFalse((self.avail / "app.example.com").exists())
        self.assertFalse((self.enabled / "app.example.com").exists())

    def test_apply_enable_backup_and_reload(self) -> None:
        spec1 = helper.validate_spec(make_proxy_spec(upstream="http://127.0.0.1:8080"))
        spec2 = helper.validate_spec(make_proxy_spec(upstream="http://127.0.0.1:9090"))
        ok_res = {"ok": True, "returncode": 0, "command": ["nginx", "-t"], "stdout": "", "stderr": "syntax is ok"}

        with mock.patch.object(helper, "_run_nginx", return_value=ok_res) as run_mock:
            r1 = helper.apply_site(
                spec1,
                sites_available=self.avail,
                sites_enabled=self.enabled,
                backup_dir=self.backups,
                enable=True,
                reload_after=True,
            )
            self.assertTrue(r1["enabled"])
            self.assertTrue(r1["reloaded"])
            self.assertIsNone(r1["backup"])
            self.assertTrue((self.enabled / "app.example.com").is_symlink())

            r2 = helper.apply_site(
                spec2,
                sites_available=self.avail,
                sites_enabled=self.enabled,
                backup_dir=self.backups,
                enable=True,
            )
            self.assertIsNotNone(r2["backup"])
            self.assertIn("127.0.0.1:8080", Path(r2["backup"]).read_text(encoding="utf-8"))
            self.assertIn("127.0.0.1:9090", (self.avail / "app.example.com").read_text(encoding="utf-8"))
            self.assertGreaterEqual(run_mock.call_count, 3)

    def test_apply_rolls_back_when_nginx_test_fails(self) -> None:
        existing = self.avail / "app.example.com"
        existing.write_text("# original config\n", encoding="utf-8")
        spec = helper.validate_spec(make_proxy_spec())
        fail_res = {"ok": False, "returncode": 1, "command": ["nginx", "-t"], "stdout": "", "stderr": "syntax error"}

        with mock.patch.object(helper, "_run_nginx", return_value=fail_res):
            with self.assertRaisesRegex(helper.NginxCommandError, "rolled back"):
                helper.apply_site(
                    spec,
                    sites_available=self.avail,
                    sites_enabled=self.enabled,
                    backup_dir=self.backups,
                    enable=True,
                )

        self.assertEqual(existing.read_text(encoding="utf-8"), "# original config\n")
        self.assertFalse((self.enabled / "app.example.com").exists())

    def test_list_inspect_enable_disable_delete(self) -> None:
        spec = helper.validate_spec(make_proxy_spec())
        ok_res = {"ok": True, "returncode": 0, "command": ["nginx", "-t"], "stdout": "", "stderr": ""}
        with mock.patch.object(helper, "_run_nginx", return_value=ok_res):
            helper.apply_site(
                spec,
                sites_available=self.avail,
                sites_enabled=self.enabled,
                backup_dir=self.backups,
                enable=False,
            )
            listed = helper.list_sites(self.avail, self.enabled)
            self.assertEqual(listed["count"], 1)
            self.assertFalse(listed["sites"][0]["enabled"])
            self.assertEqual(listed["sites"][0]["server_names"], ["app.example.com"])

            helper.enable_site("app.example.com", sites_available=self.avail, sites_enabled=self.enabled)
            inspected = helper.inspect_site("app.example.com", self.avail, self.enabled)
            self.assertTrue(inspected["enabled"])
            self.assertEqual(inspected["summary"]["proxy_pass"], ["http://127.0.0.1:8080"])

            helper.disable_site("app.example.com", sites_enabled=self.enabled)
            self.assertFalse((self.enabled / "app.example.com").exists())

            deleted = helper.delete_site(
                "app.example.com",
                sites_available=self.avail,
                sites_enabled=self.enabled,
                backup_dir=self.backups,
            )
            self.assertTrue(deleted["deleted"])
            self.assertFalse((self.avail / "app.example.com").exists())
            self.assertTrue(Path(deleted["backup"]).is_file())

    def test_disable_refuses_regular_file(self) -> None:
        regular = self.enabled / "handcrafted"
        regular.write_text("server {}\n", encoding="utf-8")
        with self.assertRaisesRegex(helper.ConfigError, "regular file, not a symlink"):
            helper.disable_site("handcrafted", sites_enabled=self.enabled)

    def test_cli_render_validate_only(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = helper.main(["render", "--input", str(EXAMPLE_SPEC_PATH), "--validate-only"])
        self.assertEqual(code, 0)
        data = json.loads(stdout.getvalue())
        self.assertTrue(data["valid"])
        self.assertEqual(data["name"], "app.example.com")
        self.assertIsNone(data["content"])


if __name__ == "__main__":
    unittest.main()
