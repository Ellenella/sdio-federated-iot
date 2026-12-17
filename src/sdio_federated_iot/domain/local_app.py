"""Compose and run one domain's local loop: sensor -> controller -> light.

Production (E1) runs each component as its own native Windows process
against the local Mosquitto broker, via Windows B's MQTT adapter.  Until that
adapter is in the shared tree, this module offers a **single-process dry run**
on ``InMemoryBus``:

    python -m sdio_federated_iot.domain.local_app --config configs/domain-a.example.yaml \
        --bus memory --duration 60 --run-id dry-001

Dry-run output is evidence level U/in-process only: no broker, ACLs, QoS,
network or separate processes.  It does NOT satisfy E1.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from uuid import UUID

from ..common.bus import InMemoryBus, MessageBus
from ..common.clock import Clock, SystemClock
from ..common.config import DomainConfig, load_domain_config
from ..common.logging import EventLogger
from .light import LightService, LightStateMachine, LightTiming
from .sensor import SensorService, SensorSimulator
from .traffic_controller import ControllerService, TimingLimits, TrafficController

DEFAULT_TICK_SECONDS = 0.1


@dataclass(slots=True)
class LocalDomain:
    config: DomainConfig
    sensor: SensorService
    controller: ControllerService
    light: LightService
    traffic_controller: TrafficController
    light_machine: LightStateMachine


def timing_from_config(config: DomainConfig) -> tuple[LightTiming, TimingLimits]:
    c = config.controller
    light = LightTiming(
        min_green_seconds=c.min_green_seconds,
        base_green_seconds=c.base_green_seconds,
        max_green_seconds=c.max_green_seconds,
        yellow_seconds=c.yellow_seconds,
        red_seconds=c.red_seconds,
    )
    limits = TimingLimits(
        base_green_seconds=c.base_green_seconds,
        min_green_seconds=c.min_green_seconds,
        max_green_seconds=c.max_green_seconds,
        fixed_green_seconds=c.fixed_green_seconds,
        remote_timeout_seconds=c.remote_timeout_seconds,
        # The config schema (spec §6) has one reception timeout; use it for
        # the local sensor too.
        local_timeout_seconds=c.remote_timeout_seconds,
    )
    return light, limits


def build_local_domain(
    config: DomainConfig,
    *,
    bus: MessageBus,
    clock: Clock,
    run_id: str,
    stream: IO[str] | None = None,
    boot_id: UUID | None = None,
) -> LocalDomain:
    def logger(component: str) -> EventLogger:
        return EventLogger(
            component=component, domain=config.domain_id, run_id=run_id, clock=clock, stream=stream
        )

    light_timing, limits = timing_from_config(config)
    simulator = SensorSimulator(
        domain_id=config.domain_id,
        resource_id=config.sensor_id,
        profile=config.sensor.profile,
        clock=clock,
        max_vehicle_count=config.sensor.max_vehicle_count,
        boot_id=boot_id,
    )
    traffic_controller = TrafficController(
        domain_id=config.domain_id,
        local_resource_id=config.sensor_id,
        remote_slot=config.remote_slot,
        clock=clock,
        limits=limits,
    )
    machine = LightStateMachine(light_timing, clock)
    return LocalDomain(
        config=config,
        sensor=SensorService(simulator=simulator, bus=bus, logger=logger("sensor")),
        controller=ControllerService(
            controller=traffic_controller,
            domain_id=config.domain_id,
            local_resource_id=config.sensor_id,
            remote_slot=config.remote_slot,
            controller_id=config.controller_id,
            light_id=config.light_id,
            bus=bus,
            logger=logger("traffic_controller"),
        ),
        light=LightService(
            domain_id=config.domain_id,
            light_id=config.light_id,
            machine=machine,
            bus=bus,
            logger=logger("light"),
        ),
        traffic_controller=traffic_controller,
        light_machine=machine,
    )


async def run_local_domain(
    domain: LocalDomain,
    *,
    clock: Clock,
    duration_seconds: float,
    tick_seconds: float = DEFAULT_TICK_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    sensor_enabled: Callable[[float], bool] = lambda _elapsed: True,
) -> None:
    """Drive all three components on one loop for ``duration_seconds``.

    ``sensor_enabled(elapsed)`` lets tests stop the sensor to check the
    fixed-timing fallback.
    """

    await domain.light.start()
    await domain.controller.start()
    start = clock.monotonic()
    interval = domain.config.sensor.interval_seconds
    next_sample = start
    while (now := clock.monotonic()) - start < duration_seconds:
        if now >= next_sample:
            if sensor_enabled(now - start):
                domain.sensor.step()
            next_sample += interval
        # Read the clock again per component: a sample published above was
        # stamped with a later monotonic time than ``now``.
        domain.controller.step(clock.monotonic())
        domain.light.step(clock.monotonic())
        await sleep(tick_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument(
        "--bus",
        choices=["memory"],
        required=True,
        help="'memory' = single-process dry run (MQTT arrives with Windows B's adapter)",
    )
    parser.add_argument("--duration", type=float, default=60.0, help="seconds")
    parser.add_argument("--run-id", default="dry-run")
    parser.add_argument("--log-file", type=Path, help="JSON-lines log (default stdout)")
    args = parser.parse_args(argv)
    if args.duration <= 0:
        parser.error("--duration must be positive")

    config = load_domain_config(args.config)
    clock = SystemClock()
    stream = args.log_file.open("a", encoding="utf-8") if args.log_file else sys.stdout
    try:
        domain = build_local_domain(
            config, bus=InMemoryBus(record=False), clock=clock, run_id=args.run_id, stream=stream
        )
        asyncio.run(run_local_domain(domain, clock=clock, duration_seconds=args.duration))
    except KeyboardInterrupt:
        return 130
    finally:
        if stream is not sys.stdout:
            stream.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
