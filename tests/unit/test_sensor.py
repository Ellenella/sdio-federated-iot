"""Unit tests for deterministic simulated sensors."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.models import Density
from sdio_federated_iot.domain.sensor import (
    SensorSimulator,
    build_observation,
    next_count,
)

BOOT_ID = UUID("b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
PROFILE = [5, 5, 8, 8, 10, 5]
START = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


def test_next_count_cycles_profile() -> None:
    assert [next_count(PROFILE, tick) for tick in range(14)] == [
        5,
        5,
        8,
        8,
        10,
        5,
        5,
        5,
        8,
        8,
        10,
        5,
        5,
        5,
    ]


@pytest.mark.parametrize("tick", [-1, True, 1.0, "1"])
def test_next_count_rejects_invalid_tick(tick: object) -> None:
    with pytest.raises(ValueError):
        next_count(PROFILE, tick)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "profile",
    [[], [101], [-1], [True], [5.0], ["5"]],
)
def test_next_count_rejects_invalid_profile(profile) -> None:
    with pytest.raises(ValueError):
        next_count(profile, 0)


@pytest.mark.parametrize(
    ("count", "density"),
    [(0, Density.LOW), (9, Density.LOW), (10, Density.MEDIUM), (19, Density.MEDIUM), (20, Density.HIGH), (100, Density.HIGH)],
)
def test_build_observation_derives_density(count: int, density: Density) -> None:
    observation = build_observation(
        domain_id="intersection-a",
        resource_id="sensor-a",
        boot_id=BOOT_ID,
        sequence=0,
        observed_at=START,
        vehicle_count=count,
    )
    assert observation.traffic_density is density
    assert observation.vehicle_count == count


def test_simulator_generates_deterministic_observations() -> None:
    clock = FakeClock(monotonic=50.0, utc=START)
    simulator = SensorSimulator(
        domain_id="intersection-a",
        resource_id="sensor-a",
        profile=PROFILE,
        clock=clock,
        boot_id=BOOT_ID,
    )

    samples = []
    for advance in range(7):
        samples.append(simulator.sample())
        clock.advance(1)

    assert [sample.vehicle_count for sample in samples] == [5, 5, 8, 8, 10, 5, 5]
    assert [sample.traffic_density for sample in samples] == [
        Density.LOW,
        Density.LOW,
        Density.LOW,
        Density.LOW,
        Density.MEDIUM,
        Density.LOW,
        Density.LOW,
    ]
    assert [sample.sequence for sample in samples] == list(range(7))
    assert [sample.observed_at for sample in samples] == [
        START + timedelta(seconds=index) for index in range(7)
    ]
    assert all(sample.boot_id == BOOT_ID for sample in samples)


def test_new_boot_resets_sequence_and_uses_new_boot_id() -> None:
    first = SensorSimulator(
        domain_id="intersection-a",
        resource_id="sensor-a",
        profile=PROFILE,
        clock=FakeClock(utc=START),
    )
    first.sample()
    first.sample()
    assert first.sample().sequence == 2

    second = SensorSimulator(
        domain_id="intersection-a",
        resource_id="sensor-a",
        profile=PROFILE,
        clock=FakeClock(utc=START),
    )
    restarted = second.sample()
    assert restarted.sequence == 0
    assert second.boot_id != first.boot_id
    assert restarted.domain_id == "intersection-a"
    assert restarted.resource_id == "sensor-a"


def test_simulator_can_use_fixed_boot_id_for_tests() -> None:
    simulator = SensorSimulator(
        domain_id="intersection-b",
        resource_id="sensor-b",
        profile=[25, 25, 30, 30, 10, 10],
        clock=FakeClock(utc=START),
        boot_id=BOOT_ID,
    )
    sample = simulator.sample()
    assert sample.boot_id == BOOT_ID
    assert sample.traffic_density is Density.HIGH


@pytest.mark.parametrize(
    "kwargs",
    [
        {"domain_id": "intersection-c", "resource_id": "sensor-a", "profile": PROFILE},
        {"domain_id": "intersection-a", "resource_id": "Sensor-A", "profile": PROFILE},
        {"domain_id": "intersection-a", "resource_id": "sensor-a", "profile": []},
        {"domain_id": "intersection-a", "resource_id": "sensor-a", "profile": [101]},
        {
            "domain_id": "intersection-a",
            "resource_id": "sensor-a",
            "profile": [5],
            "max_vehicle_count": 0,
        },
        {
            "domain_id": "intersection-a",
            "resource_id": "sensor-a",
            "profile": [5],
            "max_vehicle_count": 101,
        },
        {
            "domain_id": "intersection-a",
            "resource_id": "sensor-a",
            "profile": [5],
            "boot_id": "not-a-uuid",
        },
    ],
)
def test_simulator_rejects_invalid_configuration(kwargs: dict) -> None:
    kwargs.setdefault("clock", FakeClock(utc=START))
    with pytest.raises((ValueError, TypeError)):
        SensorSimulator(**kwargs)


def test_simulator_profile_is_bounded_by_max_vehicle_count() -> None:
    simulator = SensorSimulator(
        domain_id="intersection-a",
        resource_id="sensor-a",
        profile=[0, 10],
        max_vehicle_count=10,
        clock=FakeClock(utc=START),
    )
    assert simulator.sample().vehicle_count == 0


def test_simulator_boot_id_is_random_uuid_by_default() -> None:
    simulator = SensorSimulator(
        domain_id="intersection-a",
        resource_id="sensor-a",
        profile=PROFILE,
        clock=FakeClock(utc=START),
    )
    assert isinstance(simulator.boot_id, UUID)
    assert simulator.boot_id != uuid4()
