#!/usr/bin/env python3
"""Validate the canonical skills and sub-agent profiles."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def front_matter(path: Path) -> dict[str, str] | None:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---":
        return None
    try:
        closing_index = lines.index("---", 1)
    except ValueError:
        return None

    metadata: dict[str, str] = {}
    for line in lines[1:closing_index]:
        key, separator, value = line.partition(":")
        if separator:
            metadata[key.strip()] = value.strip()
    return metadata


def validate_skill(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    manifest = skill_dir / "SKILL.md"
    if not manifest.is_file():
        return ["missing SKILL.md"]

    metadata = front_matter(manifest)
    if metadata is None:
        return ["SKILL.md must start with closed YAML front matter"]
    if metadata.get("name") != skill_dir.name:
        errors.append("front matter name must equal folder name")
    if not metadata.get("description"):
        errors.append("missing front matter description")
    return errors


def validate_profile(profile: Path) -> list[str]:
    metadata = front_matter(profile)
    if metadata is None:
        return ["profile must start with closed YAML front matter"]
    errors: list[str] = []
    if metadata.get("name") != profile.stem:
        errors.append("front matter name must equal file name")
    if not metadata.get("description"):
        errors.append("missing front matter description")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository whose skills/ and agents/ to validate (default: this one)")
    root = parser.parse_args().root.expanduser().resolve()
    skills_dir = root / "skills"
    agents_dir = root / "agents"
    skills = sorted(path for path in skills_dir.iterdir() if path.is_dir()) if skills_dir.is_dir() else []
    profiles = sorted(agents_dir.glob("*.md")) if agents_dir.is_dir() else []

    error_count = 0
    for skill in skills:
        for error in validate_skill(skill):
            print(f"ERROR skills/{skill.name}: {error}", file=sys.stderr)
            error_count += 1
    for profile in profiles:
        for error in validate_profile(profile):
            print(f"ERROR agents/{profile.name}: {error}", file=sys.stderr)
            error_count += 1
    if error_count:
        return 1

    print(f"{len(skills)} skills and {len(profiles)} sub-agent profiles are valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
