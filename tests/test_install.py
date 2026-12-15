from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT, load_module


install = load_module(ROOT / "bin" / "install.py", "install_under_test")


def skill(root: Path, name: str, description: str = "Does things.") -> Path:
    directory = root / "skills" / name
    (directory / "scripts" / "__pycache__").mkdir(parents=True)
    (directory / "tests").mkdir()
    (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n", encoding="utf-8")
    (directory / "scripts" / "helper.py").write_text("", encoding="utf-8")
    (directory / "scripts" / "__pycache__" / "helper.cpython-311.pyc").write_bytes(b"")
    (directory / "tests" / "test_helper.py").write_text("", encoding="utf-8")
    return directory


def profile(root: Path, name: str) -> Path:
    path = root / "agents" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: A role.\n---\n", encoding="utf-8")
    return path


class InstallTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "repo"
        self.host = Path(directory.name) / "host"
        self.destinations = {"skills": self.host / "skills", "agents": self.host / "agents"}

    def test_installs_both_kinds_without_build_junk(self) -> None:
        skill(self.root, "alpha")
        profile(self.root, "reviewer")
        install.install(self.destinations, force=False, root=self.root)
        self.assertTrue((self.host / "skills" / "alpha" / "scripts" / "helper.py").is_file())
        self.assertFalse((self.host / "skills" / "alpha" / "scripts" / "__pycache__").exists())
        self.assertFalse((self.host / "skills" / "alpha" / "tests").exists())
        self.assertTrue((self.host / "agents" / "reviewer.md").is_file())

    def test_conflict_installs_nothing(self) -> None:
        skill(self.root, "alpha")
        skill(self.root, "beta")
        (self.host / "skills" / "beta").mkdir(parents=True)
        with self.assertRaisesRegex(install.InstallError, "beta exists"):
            install.install(self.destinations, force=False, root=self.root)
        self.assertFalse((self.host / "skills" / "alpha").exists())

    def test_invalid_artefact_installs_nothing(self) -> None:
        skill(self.root, "alpha")
        skill(self.root, "beta", description="")
        with self.assertRaisesRegex(install.InstallError, "skills/beta: missing front matter description"):
            install.install(self.destinations, force=False, root=self.root)
        self.assertFalse((self.host / "skills" / "alpha").exists())

    def test_invalid_profile_installs_nothing(self) -> None:
        skill(self.root, "alpha")
        profile(self.root, "reviewer").write_text("no front matter", encoding="utf-8")
        with self.assertRaisesRegex(install.InstallError, "agents/reviewer.md"):
            install.install(self.destinations, force=False, root=self.root)
        self.assertFalse((self.host / "skills" / "alpha").exists())

    def test_force_replaces_existing(self) -> None:
        skill(self.root, "alpha")
        stale = self.host / "skills" / "alpha" / "stale.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("", encoding="utf-8")
        install.install({"skills": self.destinations["skills"]}, force=True, root=self.root)
        self.assertFalse(stale.exists())
        self.assertTrue((self.host / "skills" / "alpha" / "SKILL.md").is_file())

    def test_nothing_to_install(self) -> None:
        (self.root / "skills").mkdir(parents=True)
        with self.assertRaisesRegex(install.InstallError, "no skills found"):
            install.install({"skills": self.destinations["skills"]}, force=False, root=self.root)

    def test_agents_have_no_codex_location(self) -> None:
        with self.assertRaisesRegex(install.InstallError, "codex has no known user location for agents"):
            install.default_destination("agents", "codex", "user")

    def test_antigravity_destinations(self) -> None:
        home = Path.home()
        cwd = Path.cwd()
        self.assertEqual(install.default_destination("skills", "antigravity", "user"), home / ".gemini" / "config" / "skills")
        self.assertEqual(install.default_destination("agents", "antigravity", "user"), home / ".gemini" / "config" / "agents")
        self.assertEqual(install.default_destination("skills", "antigravity", "project"), cwd / ".agents" / "skills")
        self.assertEqual(install.default_destination("agents", "antigravity", "project"), cwd / ".agents" / "agents")


if __name__ == "__main__":
    unittest.main()
