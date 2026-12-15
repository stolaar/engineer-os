#!/usr/bin/env python3
"""Install canonical skills and sub-agent profiles into a host's directories."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from validate_skills import validate_profile, validate_skill


ROOT = Path(__file__).resolve().parent.parent
KIND_NAMES = ("skills", "agents")
IGNORED = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "tests")


class InstallError(Exception):
    pass


@dataclass(frozen=True)
class Kind:
    source: str
    discover: Callable[[Path], list[Path]]
    validate: Callable[[Path], list[str]]


@dataclass(frozen=True)
class Copy:
    source: Path
    installed: Path


def discover_skills(directory: Path) -> list[Path]:
    return sorted(path for path in directory.iterdir() if (path / "SKILL.md").is_file()) if directory.is_dir() else []


def discover_profiles(directory: Path) -> list[Path]:
    return sorted(path for path in directory.glob("*.md") if path.is_file()) if directory.is_dir() else []


KINDS = {
    "skills": Kind("skills", discover_skills, validate_skill),
    "agents": Kind("agents", discover_profiles, validate_profile),
}


def default_destination(kind: str, target: str, scope: str) -> Path:
    project = Path.cwd()
    home = Path.home()
    codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex"))
    destinations = {
        ("skills", "codex", "user"): codex_home / "skills",
        ("skills", "codex", "project"): project / ".codex" / "skills",
        ("skills", "claude", "user"): home / ".claude" / "skills",
        ("skills", "claude", "project"): project / ".claude" / "skills",
        ("skills", "gemini", "project"): project / ".agents" / "skills",
        ("skills", "antigravity", "user"): home / ".gemini" / "config" / "skills",
        ("skills", "antigravity", "project"): project / ".agents" / "skills",
        ("agents", "claude", "user"): home / ".claude" / "agents",
        ("agents", "claude", "project"): project / ".claude" / "agents",
        ("agents", "antigravity", "user"): home / ".gemini" / "config" / "agents",
        ("agents", "antigravity", "project"): project / ".agents" / "agents",
    }
    try:
        return destinations[(kind, target, scope)]
    except KeyError:
        raise InstallError(
            f"{target} has no known {scope} location for {kind}; pass --dest PATH with a single --kind"
        ) from None


def plan(destinations: dict[str, Path], force: bool, root: Path = ROOT) -> list[Copy]:
    copies: list[Copy] = []
    problems: list[str] = []
    for kind_name, destination in destinations.items():
        kind = KINDS[kind_name]
        for artefact in kind.discover(root / kind.source):
            problems += [f"{kind.source}/{artefact.name}: {error}" for error in kind.validate(artefact)]
            installed = destination / artefact.name
            if installed.resolve() == artefact.resolve():
                problems.append(f"{kind.source}/{artefact.name}: refusing to install onto itself")
            elif (installed.exists() or installed.is_symlink()) and not force:
                problems.append(f"{installed} exists (use --force to replace it)")
            copies.append(Copy(artefact, installed))
    if problems:
        raise InstallError("nothing was installed:\n  " + "\n  ".join(problems))
    if not copies:
        raise InstallError(f"no {' or '.join(destinations)} found under {root}")
    return copies


def apply(copies: list[Copy]) -> None:
    for copy in copies:
        if copy.installed.is_dir() and not copy.installed.is_symlink():
            shutil.rmtree(copy.installed)
        elif copy.installed.exists() or copy.installed.is_symlink():
            copy.installed.unlink()
        copy.installed.parent.mkdir(parents=True, exist_ok=True)
        if copy.source.is_dir():
            shutil.copytree(copy.source, copy.installed, ignore=IGNORED)
        else:
            shutil.copy2(copy.source, copy.installed)


def install(destinations: dict[str, Path], force: bool, root: Path = ROOT) -> list[Copy]:
    copies = plan(destinations, force, root)
    apply(copies)
    return copies


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=(*KIND_NAMES, "all"), default="all")
    parser.add_argument("--target", choices=("codex", "claude", "gemini", "antigravity"), default="codex")
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--dest", type=Path, help="Override the destination directory; requires a single --kind.")
    parser.add_argument("--force", action="store_true", help="Replace existing installed artefacts.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository whose skills/ and agents/ to install (default: this one).")
    args = parser.parse_args()
    if args.dest and args.kind == "all":
        parser.error("--dest requires --kind skills or --kind agents")
    return args


def resolve_destinations(args: argparse.Namespace) -> dict[str, Path]:
    if args.dest:
        return {args.kind: args.dest.expanduser()}
    kinds = KIND_NAMES if args.kind == "all" else (args.kind,)
    destinations: dict[str, Path] = {}
    for kind in kinds:
        try:
            destinations[kind] = default_destination(kind, args.target, args.scope)
        except InstallError as error:
            if args.kind != "all":
                raise
            print(f"Skipping {kind}: {error}", file=sys.stderr)
    return destinations


def main() -> int:
    args = parse_args()
    try:
        destinations = resolve_destinations(args)
        if not destinations:
            raise InstallError(f"{args.target} has no known {args.scope} locations; pass --dest PATH")
        for copy in install(destinations, args.force, args.root.expanduser().resolve()):
            print(f"Installed {copy.source.name} -> {copy.installed}")
    except (OSError, InstallError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
