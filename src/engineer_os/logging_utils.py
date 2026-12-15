"""Structured JSONL logging under XDG state directories without leaking secrets."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from engineer_os.paths import AppPaths, ensure_private_dir
from engineer_os.scheduling.clock import Clock, SystemClock


REDACT_KEYS = frozenset({"password", "api_key", "api_token", "token", "secret", "webhook_url", "uri"})


def _sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): ("[REDACTED]" if str(k).lower() in REDACT_KEYS else _sanitize(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    return value


class StructuredLogger:
    """Append-only JSONL logger writing owner-only log files under `~/.local/state/engineer-os/logs/`."""

    def __init__(self, app_paths: AppPaths, clock: Clock | None = None) -> None:
        self.logs_dir: Path = ensure_private_dir(app_paths.logs_dir)
        self.log_file: Path = self.logs_dir / "engineer-os.jsonl"
        self.clock: Clock = clock or SystemClock()

    def log(self, event: str, *, workspace: str | None = None, level: str = "info", **fields: Any) -> None:
        now: datetime = self.clock.now_utc()
        record: dict[str, Any] = {
            "ts": now.isoformat(),
            "level": level,
            "event": event,
        }
        if workspace is not None:
            record["workspace"] = workspace
        if fields:
            record["data"] = _sanitize(fields)
        line = json.dumps(record, sort_keys=True, default=str) + "\n"
        fd = os.open(self.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(self.log_file, 0o600)
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
