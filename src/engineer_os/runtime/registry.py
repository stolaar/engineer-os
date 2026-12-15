"""Runtime adapter registry and capability detection."""

from __future__ import annotations

from engineer_os.runtime.antigravity import AntigravityRuntimeAdapter
from engineer_os.runtime.base import RuntimeAdapter, RuntimeInfo
from engineer_os.runtime.claude import ClaudeRuntimeAdapter
from engineer_os.runtime.codex import CodexRuntimeAdapter


def get_runtime_adapter(provider: str) -> RuntimeAdapter | None:
    """Return a configured RuntimeAdapter instance, or None when provider == 'none'."""
    if provider == "none":
        return None
    if provider == "codex":
        return CodexRuntimeAdapter()
    if provider == "claude":
        return ClaudeRuntimeAdapter()
    if provider == "antigravity":
        return AntigravityRuntimeAdapter()
    raise ValueError(f"Unsupported runtime provider: {provider!r}.")


def detect_all_runtimes() -> list[RuntimeInfo]:
    """Detect all supported AI runtime adapters."""
    adapters: tuple[RuntimeAdapter, ...] = (
        CodexRuntimeAdapter(),
        ClaudeRuntimeAdapter(),
        AntigravityRuntimeAdapter(),
    )
    return [adapter.detect() for adapter in adapters]
