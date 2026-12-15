# 0004. Runtime adapter contract and AI agent integration

Date: 2026-12-15

## Status

Accepted

## Context

Users may already have authenticated AI coding CLIs installed (such as OpenAI Codex, Claude Code, or Antigravity) and should not be required to pay for separate API keys or install a custom LLM loop. However, CLI interfaces, sandboxing flags, structured output support, and usage policies differ across providers and versions, and users must still be able to use Engineer OS deterministically without AI.

## Decision

1. Define a capability-based `RuntimeAdapter` contract supporting availability detection, version detection, capability discovery (`supports_interactive`, `supports_non_interactive`, `supports_structured_output`, `experimental`), non-interactive execution with optional JSON Schema, interactive execution, timeout/cancellation handling, and normalized `ExecutionResult` outputs.
2. Implement adapters strictly over officially documented CLI flags with `shell=False`:
   - **Codex (`codex`)**: primary adapter using `codex exec --sandbox read-only --ephemeral --skip-git-repo-check --output-schema ... -o ...` for structured non-interactive turns and `codex --sandbox read-only` for interactive sessions.
   - **Claude Code (`claude`)**: secondary adapter using `claude -p --output-format json --permission-mode plan --json-schema ...` for structured turns and `claude` for interactive sessions.
   - **Antigravity (`agy`)**: marked `experimental = True`, using `agy --print - --output-format json --json-schema ...` and `agy --prompt-interactive ...`.
3. Never extract subscription tokens, reverse-engineer private APIs, or bypass provider restrictions.
4. Assemble bounded checkpoint context (`ContextAssembler`) with explicit `<trusted_workflow_instructions>`, `<untrusted_workspace_data>`, and `<user_input>` delimiters, excluding credentials and other workspaces.
5. Validate every AI-proposed state mutation against strict schemas and existing workspace IDs, requiring explicit user confirmation before persisting, and fall back gracefully to deterministic CLI operation if AI is disabled, unavailable, or fails.

## Consequences

- Cloud-based AI runtimes transmit only the bounded context explicitly assembled for that turn; this behavior is disclosed clearly in `README.md` and `eos doctor`.
- Adding or mocking an AI provider is isolated to a single adapter module without touching domain or persistence code.
- Users always retain full deterministic functionality when offline or without an AI runtime.
