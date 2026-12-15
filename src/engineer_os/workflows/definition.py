"""Workflow manifest discovery and pure-stdlib YAML subset parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


WORKFLOW_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class WorkflowDefinitionError(ValueError):
    """Raised when a workflow manifest is missing, malformed, or invalid."""


@dataclass(frozen=True)
class CheckpointDefinition:
    """Declarative checkpoint specification inside a workflow.yaml."""

    name: str
    description: str
    default_time: str
    expected_duration_minutes: int
    default_day: str | None = None


@dataclass(frozen=True)
class WorkflowDefinition:
    """Canonical workflow definition loaded from `workflows/<name>/workflow.yaml`."""

    name: str
    version: int
    description: str
    skill: str | None
    checkpoints: dict[str, CheckpointDefinition]
    path: Path


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            return line[:idx]
    return line


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if val == "":
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        if len(val) >= 2:
            inner = val[1:-1]
            if val.startswith('"'):
                return inner.replace('\\"', '"').replace("\\n", "\n")
            return inner
    if val == "true":
        return True
    if val == "false":
        return False
    if val in ("null", "~"):
        return None
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in inner.split(",")]
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def parse_simple_yaml(text: str, *, source: str = "<string>") -> dict[str, Any]:
    """Parse a clean indentation-based YAML mapping subset using only the Python stdlib."""
    tokens: list[tuple[int, int, str]] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        without_comment = _strip_comment(raw_line).rstrip()
        if not without_comment.strip():
            continue
        ws_len = len(without_comment) - len(without_comment.lstrip(" \t"))
        if "\t" in without_comment[:ws_len]:
            raise WorkflowDefinitionError(f"{source}:{lineno}: tabs are not allowed in indentation.")
        indent = ws_len
        tokens.append((lineno, indent, without_comment.lstrip(" ")))

    if not tokens:
        return {}

    def parse_block(index: int, expected_indent: int) -> tuple[Any, int]:
        if index >= len(tokens):
            return {}, index
        _, indent, content = tokens[index]
        if indent != expected_indent:
            raise WorkflowDefinitionError(
                f"{source}:{tokens[index][0]}: unexpected indentation {indent} (expected {expected_indent})."
            )
        if content.startswith("- "):
            items: list[Any] = []
            while index < len(tokens) and tokens[index][1] == expected_indent and tokens[index][2].startswith("- "):
                lineno, _, item_text = tokens[index]
                rest = item_text[2:].strip()
                if not rest:
                    index += 1
                    if index < len(tokens) and tokens[index][1] > expected_indent:
                        child, index = parse_block(index, tokens[index][1])
                        items.append(child)
                    else:
                        items.append(None)
                elif ":" in rest and not (rest.startswith('"') or rest.startswith("'")):
                    key, _, val = rest.partition(":")
                    entry: dict[str, Any] = {}
                    val = val.strip()
                    index += 1
                    if val:
                        entry[key.strip()] = _parse_scalar(val)
                    elif index < len(tokens) and tokens[index][1] > expected_indent:
                        child, index = parse_block(index, tokens[index][1])
                        entry[key.strip()] = child
                    else:
                        entry[key.strip()] = None
                    if index < len(tokens) and tokens[index][1] > expected_indent:
                        more, index = parse_block(index, tokens[index][1])
                        if not isinstance(more, dict):
                            raise WorkflowDefinitionError(f"{source}:{lineno}: expected mapping continuation.")
                        entry.update(more)
                    items.append(entry)
                else:
                    items.append(_parse_scalar(rest))
                    index += 1
            return items, index

        mapping: dict[str, Any] = {}
        while index < len(tokens):
            lineno, cur_indent, cur_content = tokens[index]
            if cur_indent < expected_indent:
                break
            if cur_indent > expected_indent:
                raise WorkflowDefinitionError(f"{source}:{lineno}: unexpected extra indentation.")
            if cur_content.startswith("- "):
                break
            if ":" not in cur_content:
                raise WorkflowDefinitionError(f"{source}:{lineno}: expected 'key: value' mapping entry.")
            key, _, rest = cur_content.partition(":")
            key_name = key.strip()
            if not key_name:
                raise WorkflowDefinitionError(f"{source}:{lineno}: empty mapping key.")
            val_text = rest.strip()
            index += 1
            if val_text:
                mapping[key_name] = _parse_scalar(val_text)
            elif index < len(tokens) and tokens[index][1] > expected_indent:
                child, index = parse_block(index, tokens[index][1])
                mapping[key_name] = child
            else:
                mapping[key_name] = {}
        return mapping, index

    parsed, next_idx = parse_block(0, tokens[0][1])
    if next_idx != len(tokens):
        raise WorkflowDefinitionError(f"{source}:{tokens[next_idx][0]}: trailing unparsed content.")
    if not isinstance(parsed, dict):
        raise WorkflowDefinitionError(f"{source}: top-level YAML document must be a mapping.")
    return parsed


def load_workflow_definition(manifest_path: Path) -> WorkflowDefinition:
    if not manifest_path.is_file():
        raise WorkflowDefinitionError(f"Workflow manifest not found: {manifest_path}")
    raw = parse_simple_yaml(manifest_path.read_text(encoding="utf-8"), source=str(manifest_path))
    name = raw.get("name")
    if not isinstance(name, str) or not WORKFLOW_NAME_RE.fullmatch(name):
        raise WorkflowDefinitionError(f"{manifest_path}: invalid workflow name {name!r}.")
    if manifest_path.parent.name != name:
        raise WorkflowDefinitionError(
            f"{manifest_path}: workflow name {name!r} must match folder name {manifest_path.parent.name!r}."
        )
    version = raw.get("version", 1)
    if not isinstance(version, int) or version < 1:
        raise WorkflowDefinitionError(f"{manifest_path}: version must be a positive integer.")
    description = raw.get("description")
    if not isinstance(description, str) or not description.strip():
        raise WorkflowDefinitionError(f"{manifest_path}: description is required.")
    skill = raw.get("skill")
    if skill is not None and (not isinstance(skill, str) or not skill.strip()):
        raise WorkflowDefinitionError(f"{manifest_path}: skill must be a non-empty string when set.")

    raw_cps = raw.get("checkpoints", {})
    if not isinstance(raw_cps, dict):
        raise WorkflowDefinitionError(f"{manifest_path}: checkpoints must be a mapping.")
    checkpoints: dict[str, CheckpointDefinition] = {}
    for cp_name, cp_body in raw_cps.items():
        if not isinstance(cp_body, dict):
            raise WorkflowDefinitionError(f"{manifest_path}: checkpoint {cp_name!r} must be a mapping.")
        checkpoints[str(cp_name)] = CheckpointDefinition(
            name=str(cp_name),
            description=str(cp_body.get("description", "")).strip(),
            default_time=str(cp_body.get("default_time", "09:00")),
            expected_duration_minutes=int(cp_body.get("expected_duration_minutes", 3)),
            default_day=cp_body.get("default_day"),
        )
    return WorkflowDefinition(
        name=name,
        version=version,
        description=description.strip(),
        skill=skill,
        checkpoints=checkpoints,
        path=manifest_path,
    )


def discover_workflows(repo_root: Path) -> list[WorkflowDefinition]:
    workflows_dir = repo_root / "workflows"
    if not workflows_dir.is_dir():
        return []
    found: list[WorkflowDefinition] = []
    for entry in sorted(workflows_dir.iterdir()):
        manifest = entry / "workflow.yaml"
        if entry.is_dir() and manifest.is_file():
            found.append(load_workflow_definition(manifest))
    return found
