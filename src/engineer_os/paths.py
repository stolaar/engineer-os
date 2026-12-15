"""XDG paths, workspace isolation, and safe filesystem helpers."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


WORKSPACE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
APP_DIR_NAME = "engineer-os"


class PathSecurityError(ValueError):
    """Raised when a workspace name or path violates isolation/traversal constraints."""


def validate_workspace_name(name: str) -> str:
    """Validate that a workspace name is a single safe lowercase identifier."""
    if not isinstance(name, str) or not WORKSPACE_NAME_RE.fullmatch(name):
        raise PathSecurityError(
            "Workspace name must match ^[a-z0-9][a-z0-9_-]{0,63}$ (lowercase letters, digits, '-' or '_')."
        )
    return name


def ensure_within(base: Path, candidate: Path) -> Path:
    """Verify `candidate` resolves inside `base` to prevent directory traversal."""
    resolved_base = base.resolve()
    resolved_candidate = candidate.resolve()
    if resolved_candidate != resolved_base and not resolved_candidate.is_relative_to(resolved_base):
        raise PathSecurityError(f"Refusing path outside workspace boundary: {candidate}")
    return resolved_candidate


def ensure_private_dir(path: Path) -> Path:
    """Create `path` if absent and enforce owner-only 0o700 permissions."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_private_file(path: Path, content: str) -> Path:
    """Atomically write `content` to `path` with owner-only 0o600 permissions."""
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        path.chmod(0o600)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return path


@dataclass(frozen=True)
class AppPaths:
    """Top-level XDG paths for Engineer OS configuration, data, and state."""

    config_dir: Path
    data_dir: Path
    state_dir: Path

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        config_home: Path | None = None,
        data_home: Path | None = None,
        state_home: Path | None = None,
    ) -> AppPaths:
        environ = os.environ if env is None else env
        home_override = environ.get("ENGINEER_OS_HOME")
        if home_override:
            base = Path(home_override).expanduser().resolve()
            return cls(
                config_dir=config_home.expanduser().resolve() if config_home else base / "config" / APP_DIR_NAME,
                data_dir=data_home.expanduser().resolve() if data_home else base / "data" / APP_DIR_NAME,
                state_dir=state_home.expanduser().resolve() if state_home else base / "state" / APP_DIR_NAME,
            )

        home = Path.home()
        cfg_root = config_home or Path(environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        data_root = data_home or Path(environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
        state_root = state_home or Path(environ.get("XDG_STATE_HOME") or (home / ".local" / "state"))
        return cls(
            config_dir=cfg_root.expanduser().resolve() / APP_DIR_NAME,
            data_dir=data_root.expanduser().resolve() / APP_DIR_NAME,
            state_dir=state_root.expanduser().resolve() / APP_DIR_NAME,
        )

    @property
    def global_config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def workspaces_config_dir(self) -> Path:
        return self.config_dir / "workspaces"

    @property
    def workspaces_data_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def workflow_runs_dir(self) -> Path:
        return self.state_dir / "workflow-runs"

    def workspace(self, name: str) -> WorkspacePaths:
        safe_name = validate_workspace_name(name)
        config_file = ensure_within(self.workspaces_config_dir, self.workspaces_config_dir / f"{safe_name}.toml")
        root_dir = ensure_within(self.workspaces_data_dir, self.workspaces_data_dir / safe_name)
        return WorkspacePaths(name=safe_name, config_file=config_file, root_dir=root_dir)


@dataclass(frozen=True)
class WorkspacePaths:
    """Isolated directory and file paths for a single Engineer OS workspace."""

    name: str
    config_file: Path
    root_dir: Path

    @property
    def state_dir(self) -> Path:
        return ensure_within(self.root_dir, self.root_dir / "state")

    @property
    def db_file(self) -> Path:
        return ensure_within(self.root_dir, self.state_dir / "accountability.db")

    @property
    def projects_dir(self) -> Path:
        return ensure_within(self.root_dir, self.root_dir / "projects")

    @property
    def daily_dir(self) -> Path:
        return ensure_within(self.root_dir, self.root_dir / "daily")

    @property
    def weekly_dir(self) -> Path:
        return ensure_within(self.root_dir, self.root_dir / "weekly")

    @property
    def artifacts_dir(self) -> Path:
        return ensure_within(self.root_dir, self.root_dir / "artifacts")

    @property
    def backups_dir(self) -> Path:
        return ensure_within(self.root_dir, self.root_dir / "backups")

    def ensure_layout(self) -> None:
        ensure_private_dir(self.config_file.parent)
        ensure_private_dir(self.root_dir)
        for subdir in (
            self.state_dir,
            self.projects_dir,
            self.daily_dir,
            self.weekly_dir,
            self.artifacts_dir,
            self.backups_dir,
        ):
            ensure_private_dir(subdir)
