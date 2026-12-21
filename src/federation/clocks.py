"""Injectable clocks for lease and fencing logic.

Monotonic values are host-local and must not be subtracted across hosts.
UTC is for cross-host evidence only when skew is measured.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol


class MonoClock(Protocol):
    def monotonic(self) -> float: ...


class WallClock(Protocol):
    def time(self) -> float: ...


@dataclass
class SystemClocks:
    def monotonic(self) -> float:
        return time.monotonic()

    def time(self) -> float:
        return time.time()


@dataclass
class FakeClocks:
    """Deterministic clocks for isolated tests."""

    mono: float = 0.0
    wall: float = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds
