"""Legal local traffic-light phase machine driven by a monotonic clock."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from ..common.clock import Clock
from ..common.models import LightCommand, LightState, parse_wire
from ..common.topics import light_command, light_state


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

    @property
    def current_green_seconds(self) -> int:
        """Duration of the current (or most recent) GREEN phase."""

        return self._current_green_seconds

    @property
    def timing(self) -> LightTiming:
        return self._timing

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


class LightService:
    """Applies local next-green requests and publishes phase transitions.

    Accepts only ``LightCommand`` for its own light on its own command topic.
    Out-of-range or malformed commands are logged and ignored; the light then
    keeps its current schedule (base green when nothing is pending).
    """

    def __init__(self, *, domain_id: str, light_id: str, machine: LightStateMachine, bus, logger) -> None:
        self._light_id = light_id
        self._machine = machine
        self._bus = bus
        self._logger = logger
        self.command_topic = light_command(domain_id, light_id)
        self.state_topic = light_state(domain_id, light_id)
        self._last_phase: Phase | None = None
        self.rejected_commands = 0

    async def start(self) -> None:
        await self._bus.subscribe(self.command_topic, self.on_command, qos=1)
        self._publish_state()

    def on_command(self, topic: str, payload: bytes) -> None:
        try:
            if topic != self.command_topic:
                raise ValueError("unexpected topic")
            command = parse_wire(LightCommand, payload)
            if command.light_id != self._light_id:
                raise ValueError("command for another light")
            self._machine.request_duration(command.next_green_seconds)
        except ValueError as exc:
            self.rejected_commands += 1
            self._logger.emit(
                "light_command_rejected", level="WARNING", reason=type(exc).__name__
            )

    def step(self, now: float) -> Phase:
        phase = self._machine.tick(now)
        if phase is not self._last_phase:
            self._publish_state()
        return phase

    def _publish_state(self) -> None:
        previous = self._last_phase
        phase = self._machine.phase
        self._last_phase = phase
        state = LightState(
            light_id=self._light_id,
            phase=phase.value,
            green_seconds=self._machine.current_green_seconds,
        )
        self._bus.publish(self.state_topic, state.model_dump_json().encode("utf-8"), qos=1, retain=False)
        self._logger.emit(
            "light_transition",
            from_phase=None if previous is None else previous.value,
            to_phase=phase.value,
            green_seconds=self._machine.current_green_seconds,
        )


def main(argv: list[str] | None = None) -> int:
    """``python -m sdio_federated_iot.domain.light --config ...`` (see domain/process.py)."""

    from .process import component_main

    return component_main("light", argv)


if __name__ == "__main__":
    raise SystemExit(main())
