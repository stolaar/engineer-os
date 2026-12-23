"""Load one store's secrets for one environment from the shared credentials file."""

from __future__ import annotations

import os
import stat
import tomllib
from pathlib import Path


DEFAULT_PATH = Path.home() / ".config" / "engineer-os" / "credentials.toml"
LEGACY_DEFAULT_PATH = Path.home() / ".config" / "engineering-ai-setup" / "credentials.toml"
PRIMARY_PATH_VARIABLE = "ENGINEER_OS_CREDENTIALS"
PATH_VARIABLE = "ENGINEERING_AI_SETUP_CREDENTIALS"


class CredentialsError(RuntimeError):
    pass


def credentials_path() -> Path:
    primary_override = os.environ.get(PRIMARY_PATH_VARIABLE)
    if primary_override:
        return Path(primary_override).expanduser()
    legacy_override = os.environ.get(PATH_VARIABLE)
    if legacy_override:
        return Path(legacy_override).expanduser()
    if DEFAULT_PATH.exists() or not LEGACY_DEFAULT_PATH.exists():
        return DEFAULT_PATH
    return LEGACY_DEFAULT_PATH


def load_credentials(
    environment: str, store: str, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> dict[str, str]:
    path = credentials_path()
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        raise CredentialsError("Credentials file not found; ask the user to create it") from None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise CredentialsError("Credentials file must not be accessible by group or others; ask the user to chmod 600 it")
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except tomllib.TOMLDecodeError:
        raise CredentialsError("Credentials file is not valid TOML; ask the user to fix it") from None

    section = document.get(environment, {}).get(store)
    if not isinstance(section, dict):
        raise CredentialsError(
            f"Credentials file has no [{environment}.{store}] section; ask the user to add it"
        )
    missing = [key for key in required if not isinstance(section.get(key), str) or not section[key]]
    if missing:
        raise CredentialsError(
            f"[{environment}.{store}] is missing {', '.join(missing)}; ask the user to add it"
        )
    present = [key for key in optional if isinstance(section.get(key), str) and section[key]]
    return {key: section[key] for key in (*required, *present)}
