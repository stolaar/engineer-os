#!/usr/bin/env python3
"""Create a canonical Agent Skill folder."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

TEMPLATE = """---
name: {name}
description: Describe the repeatable task this skill handles and when to use it.
---

## Outcome

Describe the result the agent should produce.

## Workflow

Add only the steps and constraints that materially improve this repeatable task.
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a canonical Agent Skill folder.")
    parser.add_argument("name", help="Lowercase kebab-case skill name.")
    args = parser.parse_args()

    if not NAME_PATTERN.fullmatch(args.name):
        parser.error("name must be lowercase kebab-case")

    skill_dir = SKILLS_DIR / args.name
    if skill_dir.exists():
        print(f"Skill already exists: {skill_dir}", file=sys.stderr)
        return 1

    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(TEMPLATE.format(name=args.name), encoding="utf-8")
    print(f"Created {skill_dir / 'SKILL.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
