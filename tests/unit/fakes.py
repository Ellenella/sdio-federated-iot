"""In-memory fakes. Everything built on these is an ISOLATED/MOCK test."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from sdio_federated_iot.domain.agent import AgentConfig, DomainAgent  # noqa: E402
from sdio_federated_iot.common.topics import local_observation as observation_topic  # noqa: E402
from sdio_federated_iot.common.topics import peer_ingress as ingress_topic  # noqa: E402
from sdio_federated_iot.domain.forwarder import SourceForwarder  # noqa: E402
from sdio_federated_iot.domain.mqtt_client import Message, MqttError  # noqa: E402

A, B = "intersection-a", "intersection-b"
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"


def session(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"
BOOT = "b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce"
SOURCE_TOPIC = observation_topic(B, "sensor-b")


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0
        self.start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    def monotonic(self) -> float:
        return self.t

    def utc_now(self) -> datetime:
        return self.start + timedelta(seconds=self.t - 100.0)


class FakeBus:
    def __init__(self, fail_connect: bool = False) -> None:
        self.fail_connect = fail_connect
        self.connected = False
        self.closed = False
        self.handlers: dict[str, list] = {}
        self.published: list[tuple[str, dict]] = []
        self.subscribe_calls = 0
        self.gate: asyncio.Event | None = None

    async def connect(self):
        if self.gate:
            await self.gate.wait()
        if self.fail_connect:
            raise MqttError("refused")
        self.connected = True

    async def subscribe(self, topic, handler):
        self.subscribe_calls += 1
        self.handlers.setdefault(topic, []).append(handler)

    async def unsubscribe(self, topic, handler):
        self.handlers[topic].remove(handler)
        if not self.handlers[topic]:
            del self.handlers[topic]

    def publish(self, topic, payload, expiry_seconds):
        if not self.connected:
            return False
        self.published.append((topic, json.loads(payload)))
        return True

    def is_connected(self):
        return self.connected

    async def close(self):
        self.connected, self.closed = False, True

    def deliver(self, topic, body):
        payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        for handler in list(self.handlers.get(topic, ())):
            handler(Message(topic, payload))


class FakeFederation:
    def __init__(self) -> None:
        self.sessions = 0
        self.assignments: list[dict] = []
        self.acks: list[dict] = []
        self.poll_error: Exception | None = None
        self.ack_error: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.polls = 0
        self.resources: list[dict] = []
        self.snapshot_reply = None
        self.snapshot_error: Exception | None = None

    async def register(self, request):
        self.sessions += 1
        return {"session_id": session(self.sessions), "poll_interval_seconds": 1}

    async def poll(self, request):
        self.polls += 1
        reply = {"session_id": request["session_id"], "assignments": list(self.assignments)}
        if self.gate:
            await self.gate.wait()
        if self.poll_error:
            raise self.poll_error
        return reply

    async def ack(self, request):
        if self.ack_error:
            raise self.ack_error
        self.acks.append(request)
        return {}

    async def discover(self, request):
        return {"resources": self.resources}

    async def snapshot(self, request):
        if self.snapshot_error:
            raise self.snapshot_error
        return {"request_id": request["request_id"], "observation": self.snapshot_reply}


def assignment(revision=1, lease=9, **overrides):
    data = {
        "uid": UID,
        "generation": 1,
        "revision": revision,
        "role": "source",
        "source_domain": B,
        "source_resource": "sensor-b",
        "target_domain": A,
        "target_slot": "upstream-traffic",
        "schema": "traffic.observation.v1",
        "source_topic": SOURCE_TOPIC,
        "peer_endpoint": {"host": "intersection-a.lab", "port": 8883},
        "ingress_topic": ingress_topic(A, B, UID, revision),
        "max_age_seconds": 5,
        "lease_seconds": lease,
    }
    data.update(overrides)
    return data


def observation(clock, sequence=1, count=25, **overrides):
    data = {
        "schema": "traffic.observation.v1",
        "resource_id": "sensor-b",
        "domain_id": B,
        "boot_id": BOOT,
        "sequence": sequence,
        "observed_at": clock.utc_now().isoformat().replace("+00:00", "Z"),
        "vehicle_count": count,
        "traffic_density": "LOW" if count <= 9 else "MEDIUM" if count <= 19 else "HIGH",
    }
    data.update(overrides)
    return data


class Rig:
    def __init__(self) -> None:
        self.clock = FakeClock()
        self.local = FakeBus()
        self.peers: list[FakeBus] = []
        self.federation = FakeFederation()
        self.peer_fails = False
        self.peer_gate: asyncio.Event | None = None
        resources = [{"id": "sensor-b", "kind": "sensor", "capability": "vehicle-count",
                      "schema": "traffic.observation.v1", "export": True}]
        self.agent: DomainAgent | None = None
        self.forwarder = SourceForwarder(
            B,
            self.local,
            self._peer,
            {A: ("intersection-a.lab", 8883)},
            lambda r: self.agent.export_allowed(r),
            self.clock,
        )
        self.agent = DomainAgent(
            AgentConfig(B, "sensor-b", resources),
            self.federation,
            self.local,
            self.clock,
            forwarder=self.forwarder,
        )

    def _peer(self, target):
        peer = FakeBus(self.peer_fails)
        peer.gate = self.peer_gate
        self.peers.append(peer)
        return peer

    async def ready(self, *assignments):
        await self.agent.start_local()
        await self.agent.register()
        self.federation.assignments = list(assignments)
        await self.agent.poll()

    def sent(self):
        return [m for peer in self.peers for m in peer.published]

    def sample(self, sequence=1, **kw):
        self.local.deliver(SOURCE_TOPIC, observation(self.clock, sequence, **kw))
