from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT


SCRIPT = ROOT / "bin" / "daily-briefing.sh"


@unittest.skipUnless(shutil.which("zsh"), "zsh is required to run bin/daily-briefing.sh")
class DailyBriefingScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / ".gemini" / "config" / "skills" / "discord-notify").mkdir(parents=True)
        bin_dir = self.home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        self.captured_args = self.home / "captured_args.txt"
        fake_agy = bin_dir / "agy"
        fake_agy.write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$@\" > \"{self.captured_args}\"\n",
            encoding="utf-8",
        )
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        }
        return subprocess.run(
            [str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_fails_when_email_is_missing(self) -> None:
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("email argument is required", result.stderr)
        self.assertFalse(self.captured_args.exists())

    def test_fails_when_only_target_flag_is_passed(self) -> None:
        result = self.run_script("--target", "work.discord")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("email argument is required", result.stderr)
        self.assertFalse(self.captured_args.exists())

    def test_fails_when_email_is_malformed(self) -> None:
        result = self.run_script("work-digest.discord")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid email address", result.stderr)
        self.assertFalse(self.captured_args.exists())

    def test_fails_when_email_flag_value_is_empty(self) -> None:
        for args in (("--email",), ("--email", ""), ("--email=",)):
            result = self.run_script(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.captured_args.exists())

    def test_accepts_positional_email_with_default_target(self) -> None:
        result = self.run_script("alice@example.com")
        self.assertEqual(result.returncode, 0, result.stderr)
        agy_args = self.captured_args.read_text(encoding="utf-8")
        self.assertIn("alice@example.com", agy_args)
        self.assertIn("AGY_ACCOUNT=alice@example.com", agy_args)
        self.assertIn("--target work-digest.discord", agy_args)

    def test_accepts_positional_email_and_target(self) -> None:
        result = self.run_script("alice@example.com", "personal.discord")
        self.assertEqual(result.returncode, 0, result.stderr)
        agy_args = self.captured_args.read_text(encoding="utf-8")
        self.assertIn("AGY_ACCOUNT=alice@example.com", agy_args)
        self.assertIn("--target personal.discord", agy_args)

    def test_accepts_flag_email_and_target(self) -> None:
        result = self.run_script("--email", "bob@example.com", "--target", "work.discord")
        self.assertEqual(result.returncode, 0, result.stderr)
        agy_args = self.captured_args.read_text(encoding="utf-8")
        self.assertIn("AGY_ACCOUNT=bob@example.com", agy_args)
        self.assertIn("--target work.discord", agy_args)

    def test_rejects_extra_positional_arguments(self) -> None:
        result = self.run_script("alice@example.com", "work.discord", "extra")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected extra arguments", result.stderr)
        self.assertFalse(self.captured_args.exists())


if __name__ == "__main__":
    unittest.main()
