"""Deterministic simulated sensor producing strict Observation records."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

from ..common.clock import Clock
from ..common.models import Observation, density_for_count
from ..common.topics import local_observation
from ..common.validation import (
    OBSERVATION_SCHEMA,
    validate_domain,
    validate_identifier,
)


def next_count(profile: Sequence[int], tick: int) -> int:
    """Return the scripted count for a nonnegative tick."""

    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
        raise ValueError("tick must be a nonnegative integer")
    counts = tuple(profile)
    if not counts:
        raise ValueError("profile must not be empty")
    for index, count in enumerate(counts):
        if isinstance(count, bool) or not isinstance(count, int):
            raise ValueError(f"profile[{index}] must be an integer")
        if not 0 <= count <= 100:
            raise ValueError(f"profile[{index}] must be between 0 and 100")
    return counts[tick % len(counts)]


def build_observation(
    *,
    domain_id: str,
    resource_id: str,
    boot_id: UUID,
    sequence: int,
    observed_at: datetime,
    vehicle_count: int,
) -> Observation:
    """Build a validated observation with density derived from the count."""

    return Observation(
        schema=OBSERVATION_SCHEMA,
        domain_id=domain_id,
        resource_id=resource_id,
        boot_id=boot_id,
        sequence=sequence,
        observed_at=observed_at,
        vehicle_count=vehicle_count,
        traffic_density=density_for_count(vehicle_count),
    )


class SensorSimulator:
    """Owns a scripted profile, boot identity, tick position, and sequence."""

    def __init__(
        self,
        *,
        domain_id: str,
        resource_id: str,
        profile: Sequence[int],
        clock: Clock,
        max_vehicle_count: int = 100,
        boot_id: UUID | None = None,
    ) -> None:
        self._domain_id = validate_domain(domain_id)
        self._resource_id = validate_identifier(resource_id, "resource_id")
        if (
            isinstance(max_vehicle_count, bool)
            or not isinstance(max_vehicle_count, int)
            or not 1 <= max_vehicle_count <= 100
        ):
            raise ValueError("max_vehicle_count must be an integer between 1 and 100")
        self._max_vehicle_count = max_vehicle_count
        counts = tuple(profile)
        if not counts:
            raise ValueError("profile must not be empty")
        for index, count in enumerate(counts):
            if isinstance(count, bool) or not isinstance(count, int):
                raise ValueError(f"profile[{index}] must be an integer")
            if not 0 <= count <= max_vehicle_count:
                raise ValueError(
                    f"profile[{index}] must be between 0 and max_vehicle_count"
                )
        if boot_id is not None and not isinstance(boot_id, UUID):
            raise TypeError("boot_id must be a UUID")
        self._profile = counts
        self._clock = clock
        self._boot_id = boot_id if boot_id is not None else uuid4()
        self._tick = 0
        self._sequence = 0

    @property
    def boot_id(self) -> UUID:
        return self._boot_id

    @property
    def domain_id(self) -> str:
        return self._domain_id

    @property
    def resource_id(self) -> str:
        return self._resource_id

    def sample(self) -> Observation:
        """Return one observation and advance the script and sequence."""

        observation = build_observation(
            domain_id=self._domain_id,
            resource_id=self._resource_id,
            boot_id=self._boot_id,
            sequence=self._sequence,
            observed_at=self._clock.utc_now(),
            vehicle_count=next_count(self._profile, self._tick),
        )
        self._tick += 1
        self._sequence += 1
        return observation


class SensorService:
    """Publishes one scripted observation per ``step`` to the local topic."""

    def __init__(self, *, simulator: SensorSimulator, bus, logger) -> None:
        self._simulator = simulator
        self._bus = bus
        self._logger = logger
        self.topic = local_observation(simulator.domain_id, simulator.resource_id)
        self.published = 0

    def step(self) -> Observation:
        observation = self._simulator.sample()
        self._bus.publish(
            self.topic, observation.model_dump_json().encode("utf-8"), qos=1, retain=False
        )
        self.published += 1
        self._logger.emit(
            "sensor_sample",
            resource_id=observation.resource_id,
            boot_id=str(observation.boot_id),
            sequence=observation.sequence,
            vehicle_count=observation.vehicle_count,
        )
        return observation


def main(argv: list[str] | None = None) -> int:
    """``python -m sdio_federated_iot.domain.sensor --config ...`` (see domain/process.py)."""

    from .process import component_main

    return component_main("sensor", argv)


if __name__ == "__main__":
    raise SystemExit(main())
