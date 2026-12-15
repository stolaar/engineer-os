# 0002. Python package and CLI architecture

Date: 2026-12-15

## Status

Accepted

## Context

Engineer OS previously consisted solely of standalone scripts in `bin/`, self-contained skill folders in `skills/`, and sub-agent profiles in `agents/`. Adding persistent workspaces, domain validation, scheduling, desktop notifications, and AI runtime adapters requires cohesive, testable Python modules and a consistent `eos` CLI while preserving two existing invariants:

1. Minimal dependencies and zero unnecessary infrastructure.
2. Self-contained skill folders (`docs/adr/0001-self-contained-skill-folders.md`) so installed skills never depend on repository code at runtime.

## Decision

1. Introduce a standard `src/engineer_os/` Python 3.11+ package configured via `pyproject.toml` with an `eos` console script entry point, plus an executable `bin/eos` launcher that runs directly from a source checkout without requiring `pip install`.
2. Use the Python 3.11+ standard library exclusively for the core runtime (`tomllib`, `sqlite3`, `zoneinfo`, `argparse`, `dataclasses`, `json`, `subprocess`, `pathlib`, `urllib`). Zero third-party runtime dependencies are required.
3. Keep `src/engineer_os/` and `skills/` strictly decoupled:
   - `src/engineer_os/` implements the `eos` runtime, CLI, persistence, scheduling, and runtime adapters.
   - `skills/` remains completely self-contained and installable via `bin/install.py`; skills may invoke the `eos` CLI when available on the user's machine and degrade gracefully with clear instructions when it is not.

## Consequences

- Contributors and users can run `./bin/eos` directly from a git clone or install `eos` via `pip install -e .` / `pipx`.
- No build step or dependency solver is needed to run tests or use Engineer OS.
- Installed skills never import `engineer_os` directly, preserving ADR 0001.
