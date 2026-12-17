"""Legal local traffic-light phase machine driven by a monotonic clock."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from ..common.clock import Clock


class Phase(StrEnum):
    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number")
    return number


@dataclass(frozen=True, slots=True)
class LightTiming:
    """Bounded green duration and fixed yellow/red durations in seconds."""

    min_green_seconds: int = 5
    base_green_seconds: int = 10
    max_green_seconds: int = 20
    yellow_seconds: int = 3
    red_seconds: int = 10

    def __post_init__(self) -> None:
        min_green = _positive_int(self.min_green_seconds, "min_green_seconds")
        base_green = _positive_int(self.base_green_seconds, "base_green_seconds")
        max_green = _positive_int(self.max_green_seconds, "max_green_seconds")
        _positive_int(self.yellow_seconds, "yellow_seconds")
        _positive_int(self.red_seconds, "red_seconds")
        if not min_green <= base_green <= max_green:
            raise ValueError(
                "green durations must satisfy min_green_seconds <= "
                "base_green_seconds <= max_green_seconds"
            )


class LightStateMachine:
    """Applies requested next-green durations only at RED -> GREEN boundaries."""

    def __init__(
        self,
        timing: LightTiming,
        clock: Clock,
        *,
        initial_phase: Phase = Phase.GREEN,
    ) -> None:
        if not isinstance(timing, LightTiming):
            raise TypeError("timing must be a LightTiming")
        if not isinstance(initial_phase, Phase):
            raise TypeError("initial_phase must be a Phase")
        start = _finite_number(clock.monotonic(), "clock.monotonic()")
        self._timing = timing
        self._clock = clock
        self._phase = initial_phase
        self._phase_started = start
        self._last_tick = start
        self._current_green_seconds = timing.base_green_seconds
        self._pending_green_seconds: int | None = None

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def phase_started(self) -> float:
        return self._phase_started

    def request_duration(self, seconds: int) -> None:
        """Queue a bounded duration for the next GREEN phase only."""

        requested = _positive_int(seconds, "seconds")
        if not self._timing.min_green_seconds <= requested <= self._timing.max_green_seconds:
            raise ValueError(
                "requested green duration must be between min_green_seconds and "
                "max_green_seconds"
            )
        self._pending_green_seconds = requested

    def tick(self, now: float) -> Phase:
        """Advance through elapsed legal boundaries and return the phase."""

        current = _finite_number(now, "now")
        if current < self._last_tick:
            raise ValueError("monotonic time must not move backwards")
        self._last_tick = current

        boundary = self._phase_started + self._phase_duration()
        while current >= boundary:
            self._phase_started = boundary
            self._advance_phase()
            boundary = self._phase_started + self._phase_duration()
        return self._phase

    def _phase_duration(self) -> int:
        if self._phase is Phase.GREEN:
            return self._current_green_seconds
        if self._phase is Phase.YELLOW:
            return self._timing.yellow_seconds
        return self._timing.red_seconds

    def _advance_phase(self) -> None:
        if self._phase is Phase.GREEN:
            self._phase = Phase.YELLOW
        elif self._phase is Phase.YELLOW:
            self._phase = Phase.RED
        else:
            self._phase = Phase.GREEN
            self._current_green_seconds = (
                self._pending_green_seconds
                if self._pending_green_seconds is not None
                else self._timing.base_green_seconds
            )
            self._pending_green_seconds = None
