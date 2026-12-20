"""Unit tests for legal bounded traffic-light transitions."""

from __future__ import annotations

import pytest

from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.domain.light import LightStateMachine, LightTiming, Phase


def make_machine(**timing_overrides) -> tuple[LightStateMachine, FakeClock]:
    timing_values = {
        "min_green_seconds": 5,
        "base_green_seconds": 10,
        "max_green_seconds": 20,
        "yellow_seconds": 3,
        "red_seconds": 10,
    }
    timing_values.update(timing_overrides)
    clock = FakeClock(monotonic=0.0)
    return LightStateMachine(LightTiming(**timing_values), clock), clock


def test_legal_cycle_applies_requested_duration_only_to_next_green() -> None:
    machine, _ = make_machine()
    machine.request_duration(17)

    assert machine.tick(0.0) is Phase.GREEN
    assert machine.tick(9.999) is Phase.GREEN
    assert machine.tick(10.0) is Phase.YELLOW
    assert machine.tick(12.999) is Phase.YELLOW
    assert machine.tick(13.0) is Phase.RED
    assert machine.tick(22.999) is Phase.RED
    assert machine.tick(23.0) is Phase.GREEN
    assert machine.tick(39.999) is Phase.GREEN
    assert machine.tick(40.0) is Phase.YELLOW


def test_pending_duration_is_consumed_once_and_then_defaults_to_base() -> None:
    machine, _ = make_machine()
    machine.request_duration(15)

    assert machine.tick(10.0) is Phase.YELLOW
    assert machine.tick(13.0) is Phase.RED
    assert machine.tick(23.0) is Phase.GREEN
    assert machine.tick(38.0) is Phase.YELLOW
    assert machine.tick(41.0) is Phase.RED
    assert machine.tick(51.0) is Phase.GREEN
    assert machine.tick(60.999) is Phase.GREEN
    assert machine.tick(61.0) is Phase.YELLOW


def test_request_during_yellow_applies_at_the_following_green() -> None:
    machine, _ = make_machine()
    assert machine.tick(10.0) is Phase.YELLOW
    machine.request_duration(6)
    assert machine.tick(12.0) is Phase.YELLOW
    assert machine.tick(13.0) is Phase.RED
    assert machine.tick(23.0) is Phase.GREEN
    assert machine.tick(28.999) is Phase.GREEN
    assert machine.tick(29.0) is Phase.YELLOW


def test_multiple_elapsed_boundaries_resolve_in_order() -> None:
    machine, _ = make_machine()
    assert machine.tick(23.0) is Phase.GREEN
    assert machine.tick(32.9) is Phase.GREEN
    assert machine.tick(33.0) is Phase.YELLOW
    assert machine.tick(36.0) is Phase.RED
    assert machine.tick(46.0) is Phase.GREEN


def test_initial_phase_can_be_red_without_skipping_yellow() -> None:
    clock = FakeClock(monotonic=100.0)
    machine = LightStateMachine(LightTiming(), clock, initial_phase=Phase.RED)
    assert machine.phase is Phase.RED
    assert machine.tick(109.9) is Phase.RED
    assert machine.tick(110.0) is Phase.GREEN
    assert machine.tick(120.0) is Phase.YELLOW
    assert machine.tick(123.0) is Phase.RED


@pytest.mark.parametrize("seconds", [4, 21, 0, -1, True, 10.0, "10"])
def test_request_duration_rejects_invalid_values(seconds: object) -> None:
    machine, _ = make_machine()
    with pytest.raises(ValueError):
        machine.request_duration(seconds)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_green_seconds": 11},
        {"max_green_seconds": 4},
        {"base_green_seconds": 0},
        {"yellow_seconds": 0},
        {"red_seconds": -1},
        {"yellow_seconds": True},
    ],
)
def test_light_timing_rejects_invalid_values(overrides: dict) -> None:
    with pytest.raises(ValueError):
        LightTiming(**overrides)


def test_tick_rejects_backwards_or_non_finite_time() -> None:
    machine, _ = make_machine()
    assert machine.tick(5.0) is Phase.GREEN
    with pytest.raises(ValueError):
        machine.tick(4.999)
    with pytest.raises(ValueError):
        machine.tick(float("nan"))
    with pytest.raises(ValueError):
        machine.tick(True)


def test_constructor_validates_types() -> None:
    with pytest.raises(TypeError):
        LightStateMachine("not timing", FakeClock())  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        LightStateMachine(LightTiming(), FakeClock(), initial_phase="GREEN")  # type: ignore[arg-type]
