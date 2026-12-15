from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.config import (  # noqa: E402
    ConfigError,
    GlobalConfig,
    WorkspaceConfig,
    detect_local_timezone,
    dump_workspace_config,
    load_global_config,
    load_workspace_config,
    save_global_config,
    save_workspace_config,
    validate_workspace_config,
)
from engineer_os.paths import AppPaths, PathSecurityError, ensure_within, validate_workspace_name  # noqa: E402


class PathsAndSecurityTest(unittest.TestCase):
    def test_rejects_traversal_and_invalid_workspace_names(self) -> None:
        for bad in ("", "../etc", "work/sub", "WORK", ".hidden", "a b", "a" * 65):
            with self.assertRaises(PathSecurityError):
                validate_workspace_name(bad)
        self.assertEqual(validate_workspace_name("work-main_1"), "work-main_1")

    def test_ensure_within_blocks_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "ws"
            base.mkdir()
            outside = Path(tmp) / "other"
            outside.mkdir()
            with self.assertRaises(PathSecurityError):
                ensure_within(base, base / ".." / "other" / "file.txt")
            inside = ensure_within(base, base / "state" / "accountability.db")
            self.assertEqual(inside, (base / "state" / "accountability.db").resolve())

    def test_xdg_and_home_override_isolation_with_private_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = AppPaths.from_env({"ENGINEER_OS_HOME": tmp})
            ws = paths.workspace("work")
            cfg = WorkspaceConfig.create_default("work", timezone_name="UTC")
            save_workspace_config(ws, cfg)
            save_global_config(paths, GlobalConfig(default_workspace="work"))

            cfg_mode = stat.S_IMODE(ws.config_file.stat().st_mode)
            dir_mode = stat.S_IMODE(ws.root_dir.stat().st_mode)
            self.assertEqual(cfg_mode, 0o600)
            self.assertEqual(dir_mode, 0o700)
            self.assertEqual(load_global_config(paths).default_workspace, "work")


class ConfigValidationTest(unittest.TestCase):
    def test_default_provider_is_antigravity(self) -> None:
        cfg = WorkspaceConfig.create_default("work", timezone_name="UTC")
        self.assertEqual(cfg.agent.provider, "antigravity")

    def test_roundtrip_workspace_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = AppPaths.from_env({"ENGINEER_OS_HOME": tmp})
            ws = paths.workspace("alpha")
            cfg = WorkspaceConfig.create_default("alpha", provider="claude", timezone_name="America/New_York")
            save_workspace_config(ws, cfg)
            loaded = load_workspace_config(ws)
            self.assertEqual(loaded, cfg)
            rendered = dump_workspace_config(cfg)
            self.assertIn('timezone = "America/New_York"', rendered)

    def test_rejects_invalid_timezone_hours_provider_or_reminders(self) -> None:
        base = WorkspaceConfig.create_default("work", timezone_name="UTC")
        with self.assertRaises(ConfigError):
            validate_workspace_config(WorkspaceConfig.create_default("work", timezone_name="Mars/Olympus"))

        bad_hours = WorkspaceConfig(
            name=base.name,
            schedule=type(base.schedule)(timezone="UTC", work_start="18:00", work_end="09:00"),
        )
        with self.assertRaisesRegex(ConfigError, "work_start"):
            validate_workspace_config(bad_hours)

        bad_provider = WorkspaceConfig(
            name=base.name,
            agent=type(base.agent)(provider="unknown"),
            schedule=base.schedule,
        )
        with self.assertRaisesRegex(ConfigError, "agent.provider"):
            validate_workspace_config(bad_provider)

        bad_reminders = WorkspaceConfig(
            name=base.name,
            schedule=base.schedule,
            notifications=type(base.notifications)(max_reminders=5),
        )
        with self.assertRaisesRegex(ConfigError, "max_reminders"):
            validate_workspace_config(bad_reminders)

    def test_detect_local_timezone_uses_valid_tz_env_or_falls_back(self) -> None:
        with mock.patch.dict(os.environ, {"TZ": "Europe/Berlin"}):
            self.assertEqual(detect_local_timezone(), "Europe/Berlin")
        with mock.patch.dict(os.environ, {"TZ": "Invalid/Zone"}):
            detected = detect_local_timezone()
            self.assertTrue(bool(detected))


if __name__ == "__main__":
    unittest.main()
