"""Per-process entry points for the native edge components (spec §5, §13).

    python -m sdio_federated_iot.domain.light --config configs/domain-a.yaml
    python -m sdio_federated_iot.domain.traffic_controller --config configs/domain-a.yaml
    python -m sdio_federated_iot.domain.sensor --config configs/domain-a.yaml

Each process connects to the LOCAL broker only, with its own role account
(``<mqtt.local_credential_ref>_<ROLE>``, see ``common.secrets``), and runs
until Ctrl+C.  No WAMP, no peer broker, no provider: E1 runs with Ubuntu
stopped.

The MQTT connection comes from Windows B's adapter through ONE seam,
``connect_local_bus`` below.  Contract B's ``domain/mqtt_client.py`` must
expose (PROPOSED in docs/contract-review-2026-12-17.md §4a):

    async def connect_local_bus(*, host: str, port: int, client_id: str,
                                username: str, password: str) -> MessageBus

returning after CONNACK, with ``close()`` (sync or async) to disconnect.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import IO

from ..common.bus import MessageBus
from ..common.clock import Clock, SystemClock
from ..common.config import DomainConfig, load_domain_config
from ..common.logging import EventLogger
from ..common.secrets import MqttCredentials, SecretError, resolve_mqtt_credentials, role_ref

TICK_SECONDS = 0.1
COMPONENTS = ("sensor", "light", "traffic_controller")

BusFactory = Callable[..., Awaitable[MessageBus]]


class AdapterMissingError(RuntimeError):
    pass


async def connect_local_bus(*, host: str, port: int, client_id: str, username: str,
                            password: str) -> MessageBus:
    """The single seam to Windows B's MQTT adapter."""

    try:
        from . import mqtt_client  # type: ignore[attr-defined]  # B-owned module
    except ImportError as exc:
        raise AdapterMissingError(
            "domain/mqtt_client.py (Windows B) is not in this checkout yet; "
            "use local_app --bus memory for a dry run"
        ) from exc
    factory = getattr(mqtt_client, "connect_local_bus", None)
    if factory is None:
        raise AdapterMissingError("mqtt_client has no connect_local_bus(); see domain/process.py")
    bus = await factory(host=host, port=port, client_id=client_id, username=username, password=password)
    if not isinstance(bus, MessageBus):
        raise AdapterMissingError("connect_local_bus() did not return a MessageBus")
    return bus


def role_identity(config: DomainConfig, component: str) -> tuple[str, str]:
    """(role suffix for the credential ref, expected broker username)."""

    return {
        "sensor": ("sensor", config.sensor_id),
        "light": ("light", config.light_id),
        "traffic_controller": ("controller", config.controller_id),
    }[component]


async def run_component(
    component: str,
    config: DomainConfig,
    *,
    bus: MessageBus,
    clock: Clock,
    logger_stream: IO[str] | None,
    run_id: str,
    stop: asyncio.Event,
) -> None:
    from .local_app import build_local_domain

    domain = build_local_domain(config, bus=bus, clock=clock, run_id=run_id, stream=logger_stream)
    logger = EventLogger(component=component, domain=config.domain_id, run_id=run_id,
                         clock=clock, stream=logger_stream)
    logger.emit("process_started")
    if component == "light":
        await domain.light.start()
    elif component == "traffic_controller":
        await domain.controller.start()
    interval = config.sensor.interval_seconds
    next_sample = clock.monotonic()
    while not stop.is_set():
        now = clock.monotonic()
        if component == "sensor":
            if now >= next_sample:
                domain.sensor.step()
                next_sample += interval
        elif component == "light":
            domain.light.step(now)
        else:
            domain.controller.step(now)
        try:
            await asyncio.wait_for(stop.wait(), timeout=TICK_SECONDS)
        except TimeoutError:
            pass
    logger.emit("process_stopped")


async def _close(bus: MessageBus) -> None:
    close = getattr(bus, "close", None)
    if close is not None:
        result = close()
        if inspect.isawaitable(result):
            await result


def component_main(
    component: str,
    argv: list[str] | None = None,
    *,
    bus_factory: BusFactory = connect_local_bus,
    env: dict[str, str] | None = None,
) -> int:
    assert component in COMPONENTS
    parser = argparse.ArgumentParser(prog=f"python -m sdio_federated_iot.domain.{component}")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--run-id", default="local")
    parser.add_argument("--log-file", type=Path, help="JSON-lines log (default stdout)")
    parser.add_argument("--credential-ref", help="override <local_credential_ref>_<ROLE>")
    parser.add_argument("--duration", type=float, help="stop after N seconds (smoke tests)")
    args = parser.parse_args(argv)

    config = load_domain_config(args.config)
    suffix, username = role_identity(config, component)
    ref = args.credential_ref or role_ref(config.mqtt.local_credential_ref, suffix)
    try:
        creds: MqttCredentials = resolve_mqtt_credentials(ref, expected_username=username, env=env)
    except SecretError as exc:
        print(f"credential error: {exc}", file=sys.stderr)
        return 2

    stream = args.log_file.open("a", encoding="utf-8") if args.log_file else sys.stdout
    clock = SystemClock()

    async def amain() -> None:
        stop = asyncio.Event()
        bus = await bus_factory(host=config.mqtt.local_host, port=config.mqtt.local_port,
                                client_id=f"{config.domain_id}-{component}",
                                username=creds.username, password=creds.password)
        try:
            if args.duration is not None:
                asyncio.get_running_loop().call_later(args.duration, stop.set)
            await run_component(component, config, bus=bus, clock=clock,
                                logger_stream=stream, run_id=args.run_id, stop=stop)
        finally:
            await _close(bus)

    try:
        asyncio.run(amain())
    except AdapterMissingError as exc:
        print(f"MQTT adapter unavailable: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130
    finally:
        if stream is not sys.stdout:
            stream.close()
    return 0
