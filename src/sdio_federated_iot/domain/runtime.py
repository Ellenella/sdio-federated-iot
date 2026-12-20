"""Process wiring for the edge agent and requester (either domain).

Config and credential references are resolved with Windows A's common/ modules:
each "*_ref" names an environment variable holding a file path.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Mapping

from ..common.clock import SystemClock
from ..common.config import DomainConfig, load_domain_config
from ..common.logging import EventLogger
from ..common.secrets import SecretError, resolve_mqtt_credentials, resolve_path, resolve_text_secret, role_ref
from .agent import CAPABILITY, SCHEMA, AgentConfig, DomainAgent
from .coordinator_v1 import CoordinatorV1Port
from .destination import DestinationEndpoint
from .forwarder import SourceForwarder
from .input_mapper import DestinationMapper
from .mqtt_client import LocalBus, MqttSettings, PahoMqttClient
from .request import SnapshotResponder
from .wamp_client import (
    CONTRACTS,
    COORDINATOR_V1,
    SPEC,
    AutobahnWampClient,
    FederationError,
    FederationPort,
    WampSettings,
)

log = logging.getLogger("sdio")


class ConfigError(Exception):
    pass


def load_config(path: str) -> DomainConfig:
    import yaml

    try:
        config = load_domain_config(path)
    except (OSError, ValueError, yaml.YAMLError) as exc:  # pydantic errors are ValueErrors
        raise ConfigError(f"cannot load config: {exc}") from exc
    if config.mqtt.local_host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("the local broker must be on loopback")
    return config


def local_settings(cfg: DomainConfig, env: Mapping[str, str], role: str, client_id: str | None = None) -> MqttSettings:
    user = f"{role}-{cfg.domain_id[-1]}"
    ref = getattr(cfg.mqtt, f"{role}_credential_ref") or role_ref(cfg.mqtt.local_credential_ref, role)
    try:
        creds = resolve_mqtt_credentials(ref, expected_username=user, env=env)
    except SecretError as exc:
        raise ConfigError(str(exc)) from exc
    return MqttSettings(cfg.mqtt.local_host, cfg.mqtt.local_port, client_id or user,
                        username=creds.username, password=creds.password)


def peer_settings(cfg: DomainConfig, env: Mapping[str, str]) -> dict[str, MqttSettings]:
    """Trusted allowlist. TLS is mandatory for every peer."""
    settings = {}
    try:
        for target, peer in cfg.peers.items():
            creds = resolve_mqtt_credentials(peer.credential_ref, expected_username=peer.identity, env=env)
            settings[target] = MqttSettings(peer.host, peer.port, peer.identity, username=creds.username,
                                            password=creds.password, ca_path=str(resolve_path(peer.ca_ref, env)))
    except SecretError as exc:
        raise ConfigError(str(exc)) from exc
    return settings


def wamp_settings(cfg: DomainConfig, env: Mapping[str, str]) -> WampSettings:
    wamp = cfg.wamp
    try:
        secret = resolve_text_secret(wamp.secret_ref, env)
        ca = str(resolve_path(wamp.ca_ref or cfg.mqtt.peer_ca_ref, env))
    except SecretError as exc:
        raise ConfigError(str(exc)) from exc
    return WampSettings(wamp.url, wamp.realm, wamp.authid, secret, ca)


def inventory(cfg: DomainConfig) -> list[dict]:
    common = {"capability": CAPABILITY, "schema": SCHEMA}
    return [
        {"id": cfg.sensor_id, "kind": "sensor", **common, "export": cfg.sensor.export},
        {"id": cfg.remote_input_id, "kind": "controller-input", **common, "slot": cfg.remote_slot, "export": False},
    ]


async def run_agent(cfg: dict, env: Mapping[str, str], stop: asyncio.Event) -> None:
    # Resolve every credential before opening any connection.
    local = PahoMqttClient(local_settings(cfg, env, "agent"))
    peers = peer_settings(cfg, env)
    wamp_config = wamp_settings(cfg, env)
    # Router dialect: Ubuntu's running coordinator by default; "spec" keeps the
    # section 8 names and WAMP-CRA (used by the stub-coordinator tests).
    contract = env.get("SDIO_WAMP_CONTRACT", COORDINATOR_V1)
    if contract not in CONTRACTS:
        raise ConfigError(f"SDIO_WAMP_CONTRACT must be one of {', '.join(CONTRACTS)}")
    if contract == SPEC:
        wamp_config = replace(wamp_config, authmethod="wampcra")

    clock = SystemClock()
    wamp = AutobahnWampClient(cfg.domain_id, contract=contract)
    federation: FederationPort = wamp
    if contract == COORDINATOR_V1:  # translate to Ubuntu's wire; the agent keeps the spec shapes
        endpoints = {target: (s.host, s.port) for target, s in peers.items()}
        endpoints[cfg.domain_id] = (cfg.mqtt.peer_advertised_host, cfg.mqtt.peer_port)
        federation = CoordinatorV1Port(wamp, cfg.domain_id, endpoints)
    agent: DomainAgent
    bus = LocalBus(local)
    destination = DestinationEndpoint(
        mapper=DestinationMapper(domain_id=cfg.domain_id, target_slot=cfg.remote_slot,
                                 controller_id=cfg.controller_id, clock=clock, publisher=bus),
        bus=bus,
        clock=clock,
        logger=EventLogger(component="agent", domain=cfg.domain_id, run_id="agent", clock=clock),
    )
    forwarder = SourceForwarder(
        cfg.domain_id,
        local,
        lambda target: PahoMqttClient(peers[target]),
        {target: (s.host, s.port) for target, s in peers.items()},
        lambda resource: agent.export_allowed(resource),
        clock,
    )
    agent = DomainAgent(
        AgentConfig(cfg.domain_id, cfg.sensor_id, inventory(cfg)),
        federation,
        local,
        clock,
        forwarder=forwarder,
        destination=destination,
    )
    read_local = agent.read_local
    wamp.set_read_local(CoordinatorV1Port.wrap_read_local(read_local) if contract == COORDINATOR_V1 else read_local)
    wamp.on_session_lost = agent.session_lost

    async def join() -> None:
        delay = 1.0
        while not stop.is_set():
            try:
                await wamp.connect(wamp_config)
                log.info("joined WAMP realm %s", wamp_config.realm)
                return  # later reconnects are handled by Autobahn
            except FederationError as exc:
                log.warning("%s; local operation continues, retrying in %.0f s", exc, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10.0)

    async def status() -> None:
        last = None
        while True:
            now = (agent.session_id is not None, [(r["uid"], r["connected"]) for r in forwarder.route_health()])
            if now != last:
                log.info("registered=%s routes=%s", now[0], now[1])
                last = now
            await asyncio.sleep(1)

    tasks: list[asyncio.Task] = []
    try:
        await local.connect()
        await SnapshotResponder(agent, local).start()
        tasks = [asyncio.create_task(join()), asyncio.create_task(status())]
        await agent.run(stop)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await wamp.close()
        await local.close()
