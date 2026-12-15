"""Clock abstractions for deterministic scheduling and persistence."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo


class Clock(Protocol):
    """Source of current UTC and localized timestamps."""

    def now_utc(self) -> datetime: ...

    def now_local(self, tz_name: str) -> datetime: ...

    def today_local(self, tz_name: str) -> date: ...


class SystemClock:
    """Wall-clock implementation backed by the system clock."""

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def now_local(self, tz_name: str) -> datetime:
        return self.now_utc().astimezone(ZoneInfo(tz_name))

    def today_local(self, tz_name: str) -> date:
        return self.now_local(tz_name).date()


class FakeClock:
    """Deterministic mutable clock for unit tests."""

    def __init__(self, current_utc: datetime) -> None:
        if current_utc.tzinfo is None:
            raise ValueError("FakeClock requires a timezone-aware datetime")
        self._current_utc = current_utc.astimezone(timezone.utc)

    def now_utc(self) -> datetime:
        return self._current_utc

    def now_local(self, tz_name: str) -> datetime:
        return self._current_utc.astimezone(ZoneInfo(tz_name))

    def today_local(self, tz_name: str) -> date:
        return self.now_local(tz_name).date()

    def set(self, new_utc: datetime) -> None:
        if new_utc.tzinfo is None:
            raise ValueError("FakeClock requires a timezone-aware datetime")
        self._current_utc = new_utc.astimezone(timezone.utc)

    def advance(self, delta: timedelta) -> datetime:
        self._current_utc = self._current_utc + delta
        return self._current_utc
