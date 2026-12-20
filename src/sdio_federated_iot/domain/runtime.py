"""Process wiring for the Windows B agent and requester.

TEMPORARY config loader: replace with Windows A's common/config.py once it is
available. "*_ref" values name environment variables; secrets are never read
from the YAML file.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Mapping

from .agent import CAPABILITY, AgentConfig, DomainAgent
from .forwarder import SCHEMA, TARGET_SLOT, SourceForwarder, SystemClock
from .mqtt_client import MqttSettings, PahoMqttClient
from .request import SnapshotResponder
from .wamp_client import AutobahnWampClient, FederationError, WampSettings

log = logging.getLogger("sdio")


class ConfigError(Exception):
    pass


def load_config(path: str) -> dict:
    import yaml

    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read config: {exc}") from exc
    if not isinstance(data, dict) or data.get("domain_id") not in ("intersection-a", "intersection-b"):
        raise ConfigError("domain_id must be intersection-a or intersection-b")
    for key in ("sensor_id", "remote_input_id", "mqtt", "peers", "wamp", "sensor"):
        if key not in data:
            raise ConfigError(f"missing config key: {key}")
    if data["mqtt"].get("local_host") not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("the local broker must be on loopback")
    return data


def resolve(env: Mapping[str, str], ref: str) -> str:
    value = env.get(ref)
    if not value:
        raise ConfigError(f"environment variable {ref} is not set")
    return value


def _ca(env: Mapping[str, str], ref: str) -> str:
    path = resolve(env, ref)
    if not Path(path).is_file():
        raise ConfigError(f"{ref} does not point to a CA certificate file")
    return path


def local_settings(cfg: dict, env: Mapping[str, str], role: str, client_id: str | None = None) -> MqttSettings:
    user = f"{role}-{cfg['domain_id'][-1]}"
    mqtt = cfg["mqtt"]
    return MqttSettings(
        mqtt["local_host"],
        mqtt["local_port"],
        client_id or user,
        username=user,
        password=resolve(env, mqtt[f"{role}_credential_ref"]),
    )


def peer_settings(cfg: dict, env: Mapping[str, str]) -> dict[str, MqttSettings]:
    """Trusted allowlist. TLS is mandatory for every peer."""
    return {
        target: MqttSettings(
            peer["host"],
            peer["port"],
            peer["identity"],
            username=peer["identity"],
            password=resolve(env, peer["credential_ref"]),
            ca_path=_ca(env, peer["ca_ref"]),
        )
        for target, peer in cfg["peers"].items()
    }


def wamp_settings(cfg: dict, env: Mapping[str, str]) -> WampSettings:
    wamp = cfg["wamp"]
    return WampSettings(
        wamp["url"], wamp["realm"], wamp["authid"], resolve(env, wamp["secret_ref"]), _ca(env, wamp["ca_ref"])
    )


def inventory(cfg: dict) -> list[dict]:
    common = {"capability": CAPABILITY, "schema": SCHEMA}
    return [
        {"id": cfg["sensor_id"], "kind": "sensor", **common, "export": cfg["sensor"].get("export") is True},
        {"id": cfg["remote_input_id"], "kind": "controller-input", **common, "slot": TARGET_SLOT, "export": False},
    ]


async def run_agent(cfg: dict, env: Mapping[str, str], stop: asyncio.Event) -> None:
    # Resolve every credential before opening any connection.
    local = PahoMqttClient(local_settings(cfg, env, "agent"))
    peers = peer_settings(cfg, env)
    wamp_config = wamp_settings(cfg, env)

    clock = SystemClock()
    federation = AutobahnWampClient(cfg["domain_id"])
    agent: DomainAgent
    forwarder = SourceForwarder(
        cfg["domain_id"],
        local,
        lambda target: PahoMqttClient(peers[target]),
        {target: (s.host, s.port) for target, s in peers.items()},
        lambda resource: agent.export_allowed(resource),
        clock,
    )
    agent = DomainAgent(
        AgentConfig(cfg["domain_id"], cfg["sensor_id"], inventory(cfg)),
        federation,
        local,
        clock,
        forwarder=forwarder,
    )
    federation.set_read_local(agent.read_local)
    federation.on_session_lost = agent.session_lost

    async def join() -> None:
        delay = 1.0
        while not stop.is_set():
            try:
                await federation.connect(wamp_config)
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
        await federation.close()
        await local.close()
