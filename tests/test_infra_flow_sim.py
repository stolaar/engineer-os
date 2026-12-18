"""Run the Bun test suite for the infra-flow-sim skill."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class InfraFlowSimTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bun"), "bun is required to run infra-flow-sim tests")
    def test_bun_suite(self) -> None:
        result = subprocess.run(
            ["bun", "test", "tests/infra_flow_sim"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            self.fail(f"bun test failed (exit {result.returncode}):\n{result.stdout}\n{result.stderr}")


if __name__ == "__main__":
    unittest.main()
