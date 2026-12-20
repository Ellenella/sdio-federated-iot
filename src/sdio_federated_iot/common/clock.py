"""UTC and monotonic clocks with a deterministic fake for unit tests."""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable


def _ensure_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("UTC clock value must be timezone-aware")
    if value.utcoffset() != timedelta(0):
        raise ValueError("UTC clock value must use UTC")
    return value.astimezone(timezone.utc)


def _ensure_finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number")
    return number


@runtime_checkable
class Clock(Protocol):
    """Time source injected into domain logic."""

    def monotonic(self) -> float:
        """Return host-local monotonic seconds for durations and expiry."""
        ...

    def utc_now(self) -> datetime:
        """Return the current timezone-aware UTC timestamp."""
        ...


class SystemClock:
    """Wall-clock UTC plus host monotonic time for real processes."""

    def monotonic(self) -> float:
        return time.monotonic()

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock:
    """Deterministic clock whose monotonic and UTC values advance together."""

    def __init__(
        self,
        monotonic: float = 0.0,
        utc: datetime | None = None,
    ) -> None:
        self._monotonic = _ensure_finite_number(monotonic, "monotonic")
        if utc is None:
            utc = datetime(1970, 1, 1, tzinfo=timezone.utc)
        self._utc = _ensure_utc_datetime(utc)

    def monotonic(self) -> float:
        return self._monotonic

    def utc_now(self) -> datetime:
        return self._utc

    def advance(self, seconds: float) -> None:
        delta = _ensure_finite_number(seconds, "seconds")
        if delta < 0:
            raise ValueError("fake clock cannot move backwards")
        self._monotonic += delta
        self._utc += timedelta(seconds=delta)
