from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.runtime.registry import detect_all_runtimes  # noqa: E402


@unittest.skipUnless(
    os.environ.get("EOS_RUN_INTEGRATION_TESTS") == "1",
    "Opt-in real AI CLI runtime integration tests (set EOS_RUN_INTEGRATION_TESTS=1).",
)
class RealRuntimeIntegrationTest(unittest.TestCase):
    def test_detect_installed_runtimes(self) -> None:
        infos = detect_all_runtimes()
        self.assertGreaterEqual(len(infos), 3)
        self.assertTrue(any(info.available for info in infos))


if __name__ == "__main__":
    unittest.main()
