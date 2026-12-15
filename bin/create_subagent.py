#!/usr/bin/env python3
"""Create a portable sub-agent profile."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ROOT / "agents"
NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

TEMPLATE = """---
name: {name}
description: Describe this role and when a delegating agent should use it.
---

## Role

Describe the specialist perspective or bounded workstream this sub-agent owns.

## Deliverable

State the concrete result to return to the delegating agent.

## Handoff

List the evidence, decisions, and unresolved risks that must accompany the result.
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a portable sub-agent profile.")
    parser.add_argument("name", help="Lowercase kebab-case profile name.")
    args = parser.parse_args()

    if not NAME_PATTERN.fullmatch(args.name):
        parser.error("name must be lowercase kebab-case")

    profile = AGENTS_DIR / f"{args.name}.md"
    if profile.exists():
        print(f"Profile already exists: {profile}", file=sys.stderr)
        return 1

    AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    profile.write_text(TEMPLATE.format(name=args.name), encoding="utf-8")
    print(f"Created {profile}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
