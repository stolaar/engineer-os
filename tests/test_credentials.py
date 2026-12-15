from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import SKILLS, load_module


COPIES = sorted(SKILLS.glob("*/scripts/credentials.py"))
credentials = load_module(SKILLS / "clickhouse-readonly" / "scripts" / "credentials.py", "credentials_under_test")

VALID = """
[dev.clickhouse]
url = "https://ch.example:8443"
user = "reader"
password = "s3cret-value"
"""


class CredentialsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "credentials.toml"
        patcher = mock.patch.dict(os.environ, {credentials.PATH_VARIABLE: str(self.path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.directory.cleanup)

    def write(self, content: str, mode: int = 0o600) -> None:
        self.path.write_text(content, encoding="utf-8")
        self.path.chmod(mode)

    def load(self) -> dict[str, str]:
        return credentials.load_credentials("dev", "clickhouse", ("url", "user", "password"))

    def test_reads_the_requested_section(self) -> None:
        self.write(VALID)
        self.assertEqual(self.load()["user"], "reader")

    def test_optional_keys_are_returned_only_when_set(self) -> None:
        self.write(VALID)
        self.assertNotIn("database", credentials.load_credentials("dev", "clickhouse", ("url",), ("database",)))
        self.write(VALID + 'database = "analytics"\n')
        self.assertEqual(credentials.load_credentials("dev", "clickhouse", ("url",), ("database",))["database"], "analytics")

    def test_missing_file(self) -> None:
        with self.assertRaisesRegex(credentials.CredentialsError, "not found"):
            self.load()

    def test_rejects_group_or_world_readable_file(self) -> None:
        self.write(VALID, 0o644)
        with self.assertRaisesRegex(credentials.CredentialsError, "chmod 600"):
            self.load()

    def test_missing_environment_section(self) -> None:
        self.write(VALID)
        with self.assertRaisesRegex(credentials.CredentialsError, r"\[prod.clickhouse\]"):
            credentials.load_credentials("prod", "clickhouse", ("url",))

    def test_missing_key_names_the_key_only(self) -> None:
        self.write(VALID.replace('password = "s3cret-value"', ""))
        with self.assertRaisesRegex(credentials.CredentialsError, "missing password"):
            self.load()

    def test_errors_never_contain_secret_values(self) -> None:
        self.write(VALID + "\n[dev.mongodb]\nuri = \"mongodb://s3cret-value\"\n")
        with self.assertRaises(credentials.CredentialsError) as raised:
            credentials.load_credentials("dev", "mongodb", ("uri", "database"))
        self.assertNotIn("s3cret-value", str(raised.exception))

    def test_invalid_toml(self) -> None:
        self.write('password = "s3cret-value\n')
        with self.assertRaises(credentials.CredentialsError) as raised:
            self.load()
        self.assertNotIn("s3cret-value", str(raised.exception))


class CopiesTest(unittest.TestCase):
    def test_every_skill_carries_an_identical_copy(self) -> None:
        self.assertEqual(len(COPIES), 5)
        contents = {path.read_text(encoding="utf-8") for path in COPIES}
        self.assertEqual(len(contents), 1, [str(path) for path in COPIES])


if __name__ == "__main__":
    unittest.main()
