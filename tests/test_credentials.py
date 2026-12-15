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

    def test_primary_env_var_takes_precedence_over_legacy_env_var(self) -> None:
        primary_path = Path(self.directory.name) / "primary.toml"
        primary_path.write_text(VALID.replace("reader", "primary-reader"), encoding="utf-8")
        primary_path.chmod(0o600)
        self.write(VALID)
        with mock.patch.dict(os.environ, {credentials.PRIMARY_PATH_VARIABLE: str(primary_path)}):
            self.assertEqual(self.load()["user"], "primary-reader")

    def test_falls_back_to_legacy_default_path_when_only_legacy_exists(self) -> None:
        default_path = Path(self.directory.name) / "engineer-os" / "credentials.toml"
        legacy_path = Path(self.directory.name) / "engineering-ai-setup" / "credentials.toml"
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_text(VALID, encoding="utf-8")
        legacy_path.chmod(0o600)
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(credentials, "DEFAULT_PATH", default_path),
            mock.patch.object(credentials, "LEGACY_DEFAULT_PATH", legacy_path),
        ):
            os.environ.pop(credentials.PRIMARY_PATH_VARIABLE, None)
            os.environ.pop(credentials.PATH_VARIABLE, None)
            self.assertEqual(credentials.credentials_path(), legacy_path)
            default_path.parent.mkdir(parents=True)
            default_path.write_text(VALID, encoding="utf-8")
            self.assertEqual(credentials.credentials_path(), default_path)


class CopiesTest(unittest.TestCase):
    def test_every_skill_carries_an_identical_copy(self) -> None:
        self.assertEqual(len(COPIES), 5)
        contents = {path.read_text(encoding="utf-8") for path in COPIES}
        self.assertEqual(len(contents), 1, [str(path) for path in COPIES])


if __name__ == "__main__":
    unittest.main()
