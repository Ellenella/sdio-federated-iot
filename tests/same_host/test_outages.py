"""SAME-HOST fault tests with real Mosquitto 2.1.4 brokers started by the test.

The peer broker is a TLS STAND-IN for Broker A. The coordinator is a fake. Not multi-host evidence.
Covers bounded reconnect, no stale backlog replay and resubscription after broker outages (E4a groundwork).
"""

import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from .support import A, B, ROOT, UID, make_certs
from .test_mosquitto import INGRESS, PEER_ACL, READY, Broker, paho

if READY:
    from sdio_federated_iot.domain.agent import AgentConfig, DomainAgent
    from sdio_federated_iot.domain.forwarder import SourceForwarder
    from sdio_federated_iot.common.clock import SystemClock
    from sdio_federated_iot.common.topics import local_observation as observation_topic
    from sdio_federated_iot.common.topics import peer_ingress as ingress_topic
    from sdio_federated_iot.domain.mqtt_client import MqttSettings, PahoMqttClient
    from tests.unit.fakes import FakeFederation  # noqa: F401  (also puts src on the path)

SOURCE = f"domains/{B}/resources/sensor-b/observations"
BOOT = "b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce"


def sample(seq: int) -> str:
    return json.dumps({
        "schema": "traffic.observation.v1", "resource_id": "sensor-b", "domain_id": B, "boot_id": BOOT,
        "sequence": seq, "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "vehicle_count": 25, "traffic_density": "HIGH",
    })


@unittest.skipUnless(READY, "Mosquitto, paho or autobahn not available")
class BrokerOutageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.pw = {u: f"pw-{u}" for u in ("sensor-b", "agent-b")}
        acl = (ROOT / "configs/mosquitto/broker-b.acl").read_text(encoding="utf-8")
        self.local = Broker(self.dir, "local", acl, self.pw)
        self.ca, crt, key = make_certs(str(self.dir), "localhost")
        self.peer_pw = {"peer-b": "pw-peer-b", "agent-a": "pw-agent-a"}
        self.peer = Broker(self.dir, "peer", PEER_ACL, self.peer_pw, (self.ca, crt, key))
        self.addAsyncCleanup(self._cleanup)
        self.closers = []

        clock = SystemClock()
        local = PahoMqttClient(MqttSettings("127.0.0.1", self.local.port, "agent-b", "agent-b", self.pw["agent-b"]), timeout=5)
        self.local_client = local
        self.agent = None
        self.forwarder = SourceForwarder(
            B, local,
            lambda target: PahoMqttClient(MqttSettings("localhost", self.peer.port, "peer-b", "peer-b",
                                                       self.peer_pw["peer-b"], self.ca), timeout=5),
            {A: ("localhost", self.peer.port)}, lambda r: self.agent.export_allowed(r), clock, min_interval=0.1)
        self.federation = FakeFederation()
        self.agent = DomainAgent(AgentConfig(B, "sensor-b", [{"id": "sensor-b", "kind": "sensor", "capability": "vehicle-count",
                                                          "schema": "traffic.observation.v1", "export": True}]),
                                 self.federation, local, clock, forwarder=self.forwarder)
        self.sensor, _, _ = paho("sensor-b", self.pw["sensor-b"], self.local.port)
        self.closers.append(self.sensor)
        self.federation.assignments = [{
            "uid": UID, "generation": 1, "revision": 1, "role": "source", "source_domain": B, "source_resource": "sensor-b",
            "target_domain": A, "target_slot": "upstream-traffic", "schema": "traffic.observation.v1",
            "source_topic": observation_topic(B, "sensor-b"), "peer_endpoint": {"host": "localhost", "port": self.peer.port},
            "ingress_topic": ingress_topic(A, B, UID, 1), "max_age_seconds": 5, "lease_seconds": 10}]
        await self.agent.start_local()
        await self.agent.register()
        self.assertTrue(await self.agent.poll())
        self.reader = await self.new_reader()

    async def _cleanup(self):
        for c in self.closers:
            c.loop_stop()
            c.disconnect()
        await self.forwarder.set_session(None)
        await self.local_client.close()
        self.local.close()
        self.peer.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def new_reader(self):
        c, got, _ = paho("agent-a", self.peer_pw["agent-a"], self.peer.port, self.ca)
        self.closers.append(c)
        done = []
        c.on_subscribe = lambda *a: done.append(1)
        await self.until(c.is_connected, 5)  # a subscribe sent before CONNACK is silently lost
        c.subscribe(f"{INGRESS}/#", 1)
        self.assertTrue(await self.until(lambda: done, 5), "reader subscription not acknowledged")
        return got

    @staticmethod
    def sequences(got):
        return [json.loads(p)["observation"]["sequence"] for _, p in got]

    async def until(self, cond, seconds=15):
        for _ in range(int(seconds * 20)):
            if cond():
                return True
            await asyncio.sleep(0.05)
        return False

    def connected(self):
        health = self.forwarder.route_health()
        return bool(health and health[0]["connected"])

    async def test_peer_outage_drops_stale_samples_and_recovers_with_fresh_ones(self):
        await asyncio.sleep(0.5)
        self.sensor.publish(SOURCE, sample(1), 1)
        self.assertTrue(await self.until(lambda: self.sequences(self.reader) == [1]))
        self.peer.stop()
        self.assertTrue(await self.until(lambda: not self.connected(), 5), "outage not noticed")
        for seq in (2, 3, 4):  # published while the peer is down: must be dropped, not queued
            self.sensor.publish(SOURCE, sample(seq), 1)
            await asyncio.sleep(0.3)
        await self.until(lambda: self.forwarder.dropped.get("peer_unavailable", 0) >= 2, 5)
        self.assertGreaterEqual(self.forwarder.dropped.get("peer_unavailable", 0), 2, self.forwarder.dropped)
        self.peer.start()
        self.assertTrue(await self.until(self.connected, 12), "peer did not reconnect within the bounded backoff")
        self.assertTrue(await self.agent.poll())  # the lease kept running during the outage; renew it as the real poll loop would
        reader = await self.new_reader()
        await asyncio.sleep(0.8)
        self.sensor.publish(SOURCE, sample(5), 1)
        self.assertTrue(await self.until(lambda: self.sequences(reader) == [5]),
                        f"dropped={self.forwarder.dropped} health={self.forwarder.route_health()} got={self.sequences(reader)}")
        await asyncio.sleep(1)
        self.assertEqual(self.sequences(reader), [5])  # nothing from the outage was replayed

    async def test_local_broker_restart_resubscribes_and_forwarding_resumes(self):
        await asyncio.sleep(0.5)
        self.sensor.publish(SOURCE, sample(1), 1)
        self.assertTrue(await self.until(lambda: self.sequences(self.reader) == [1]))
        self.local.stop()
        self.assertTrue(await self.until(lambda: not self.local_client.is_connected(), 5))
        self.local.start()
        self.assertTrue(await self.until(self.local_client.is_connected, 12), "agent did not reconnect to the local broker")
        seq = 10
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and 10 not in self.sequences(self.reader) and len(self.sequences(self.reader)) < 2:
            self.sensor.publish(SOURCE, sample(seq), 1)  # the sensor reconnects on its own; keep trying
            seq += 1
            await asyncio.sleep(0.4)
        later = [n for n in self.sequences(self.reader) if n >= 10]
        self.assertTrue(later, "forwarding did not resume after the local broker restarted")
        self.assertTrue(self.forwarder.has_route(UID, 1))  # the route survived; nothing was re-granted


if __name__ == "__main__":
    unittest.main()
