from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from engineer_os.runtime.antigravity import AntigravityRuntimeAdapter  # noqa: E402
from engineer_os.runtime.base import ProcessOutcome  # noqa: E402
from engineer_os.runtime.claude import ClaudeRuntimeAdapter  # noqa: E402
from engineer_os.runtime.codex import CodexRuntimeAdapter  # noqa: E402
from engineer_os.runtime.registry import get_runtime_adapter  # noqa: E402


class RuntimeAdaptersTest(unittest.TestCase):
    def test_codex_detection_and_structured_execution(self) -> None:
        recorded: list[tuple[list[str], str | None]] = []

        def fake_exec(argv: list[str], stdin: str | None, _timeout: int, _cwd: Path | None) -> ProcessOutcome:
            recorded.append((list(argv), stdin))
            if "--version" in argv:
                return ProcessOutcome(0, "WARNING: test\ncodex-cli 0.175.0\n", "")
            out_idx = argv.index("-o") + 1
            schema_idx = argv.index("--output-schema") + 1
            self.assertTrue(Path(argv[schema_idx]).is_file())
            payload = {"assistant_message": "Looks good.", "questions": [], "proposed_operations": []}
            Path(argv[out_idx]).write_text(json.dumps(payload), encoding="utf-8")
            return ProcessOutcome(0, "", "")

        adapter = CodexRuntimeAdapter(binary_path="/usr/bin/codex", executor=fake_exec)  # type: ignore[arg-type]
        info = adapter.detect()
        self.assertTrue(info.available)
        self.assertEqual(info.version, "codex-cli 0.175.0")
        self.assertFalse(info.capabilities.experimental)

        res = adapter.run_non_interactive(
            "Check today",
            json_schema={"type": "object"},
            model="gpt-5",
            timeout_seconds=30,
        )
        self.assertTrue(res.ok)
        assert res.parsed_json is not None
        self.assertEqual(res.parsed_json["assistant_message"], "Looks good.")
        exec_argv, exec_stdin = recorded[1]
        self.assertEqual(exec_stdin, "Check today")
        self.assertIn("--sandbox", exec_argv)
        self.assertIn("read-only", exec_argv)
        self.assertIn("--ephemeral", exec_argv)
        self.assertIn("--model", exec_argv)

    def test_claude_adapter_envelope_parsing_and_timeout(self) -> None:
        def fake_exec(argv: list[str], _stdin: str | None, _timeout: int, _cwd: Path | None) -> ProcessOutcome:
            if "--version" in argv:
                return ProcessOutcome(0, "2.1.347 (Claude Code)\n", "")
            envelope = {
                "type": "result",
                "structured_output": {
                    "assistant_message": "Clarify the migration goal.",
                    "questions": ["Which table?"],
                    "proposed_operations": [],
                },
            }
            return ProcessOutcome(0, json.dumps(envelope), "")

        adapter = ClaudeRuntimeAdapter(binary_path="/usr/bin/claude", executor=fake_exec)  # type: ignore[arg-type]
        info = adapter.detect()
        self.assertTrue(info.available)
        self.assertEqual(info.version, "2.1.347 (Claude Code)")

        res = adapter.run_non_interactive("Review", json_schema={"type": "object"})
        self.assertTrue(res.ok)
        assert res.parsed_json is not None
        self.assertEqual(res.parsed_json["questions"], ["Which table?"])

        # Timeout normalization
        timed_out = ClaudeRuntimeAdapter(
            binary_path="/usr/bin/claude",
            executor=lambda *_a: ProcessOutcome(124, "", "timed out", timed_out=True),  # type: ignore[arg-type]
        )
        res_to = timed_out.run_non_interactive("Review", json_schema={"type": "object"})
        self.assertFalse(res_to.ok)
        self.assertTrue(res_to.timed_out)

    def test_antigravity_adapter_is_experimental_and_handles_missing_binary(self) -> None:
        missing = AntigravityRuntimeAdapter(which_fn=lambda _n: None)
        info = missing.detect()
        self.assertFalse(info.available)
        self.assertTrue(info.capabilities.experimental)
        res = missing.run_non_interactive("Hello")
        self.assertFalse(res.ok)
        self.assertIn("not found", res.error or "")

    def test_antigravity_adapter_passes_print_prompt_and_parses_envelope(self) -> None:
        recorded: list[tuple[list[str], str | None]] = []

        def fake_exec(argv: list[str], stdin: str | None, _timeout: int, _cwd: Path | None) -> ProcessOutcome:
            recorded.append((list(argv), stdin))
            envelope = {
                "conversation_id": "abc-123",
                "status": "SUCCESS",
                "response": json.dumps(
                    {
                        "assistant_message": "From response fallback",
                        "questions": [],
                        "proposed_operations": [],
                    }
                ),
                "structured_output": {
                    "assistant_message": "Captured commitment to Alex.",
                    "questions": [],
                    "proposed_operations": [{"op": "CreateCommitment", "title": "Update", "stakeholder": "Alex"}],
                },
            }
            return ProcessOutcome(0, json.dumps(envelope), "")

        adapter = AntigravityRuntimeAdapter(binary_path="/usr/bin/agy", executor=fake_exec)  # type: ignore[arg-type]
        res = adapter.run_non_interactive("Promised Alex", json_schema={"type": "object"})
        self.assertTrue(res.ok)
        assert res.parsed_json is not None
        self.assertEqual(res.parsed_json["assistant_message"], "Captured commitment to Alex.")
        argv, stdin = recorded[0]
        self.assertIn("--print=Promised Alex", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertIsNone(stdin)

        # Fallback to `response` string when `structured_output` is omitted
        def fake_exec_response_only(
            _argv: list[str], _stdin: str | None, _timeout: int, _cwd: Path | None
        ) -> ProcessOutcome:
            envelope = {
                "conversation_id": "abc-456",
                "status": "SUCCESS",
                "response": json.dumps(
                    {
                        "assistant_message": "Parsed from response string.",
                        "questions": [],
                        "proposed_operations": [],
                    }
                ),
            }
            return ProcessOutcome(0, json.dumps(envelope), "")

        adapter_resp = AntigravityRuntimeAdapter(
            binary_path="/usr/bin/agy",
            executor=fake_exec_response_only,  # type: ignore[arg-type]
        )
        res_resp = adapter_resp.run_non_interactive("Note", json_schema={"type": "object"})
        self.assertTrue(res_resp.ok)
        assert res_resp.parsed_json is not None
        self.assertEqual(res_resp.parsed_json["assistant_message"], "Parsed from response string.")

        # Envelope status=ERROR returns failure cleanly
        adapter_err = AntigravityRuntimeAdapter(
            binary_path="/usr/bin/agy",
            executor=lambda *_a: ProcessOutcome(
                0,
                json.dumps({"conversation_id": "err-1", "status": "ERROR", "error": "INVALID_ARGUMENT"}),
                "",
            ),  # type: ignore[arg-type]
        )
        res_err = adapter_err.run_non_interactive("Note", json_schema={"type": "object"})
        self.assertFalse(res_err.ok)
        self.assertIn("INVALID_ARGUMENT", res_err.error or "")

    def test_registry_none_provider(self) -> None:
        self.assertIsNone(get_runtime_adapter("none"))
        self.assertIsNotNone(get_runtime_adapter("codex"))


if __name__ == "__main__":
    unittest.main()
