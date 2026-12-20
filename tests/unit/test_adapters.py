"""ISOLATED/MOCK tests of the Paho and WAMP adapters and snapshot flow.

The real Paho and Autobahn libraries are NOT exercised here.
"""

import asyncio
import json
import unittest
from types import SimpleNamespace

from .fakes import A, B, BOOT, FakeBus, FakeClock, Rig, observation
from sdio_federated_iot.domain.mqtt_client import MqttError, MqttSettings, PahoMqttClient
from sdio_federated_iot.domain.request import SnapshotRequester, SnapshotResponder
from sdio_federated_iot.common.topics import snapshot_request
from sdio_federated_iot.domain.wamp_client import AutobahnWampClient, FederationError, WampSettings

OK = SimpleNamespace(is_failure=False)
DENIED = SimpleNamespace(is_failure=True)


class FakePaho:
    def __init__(self, connack=OK, suback=OK):
        self.connack, self.suback = connack, suback
        self.mid = 0
        self.subscribed, self.published, self.unsubscribed = [], [], []

    def username_pw_set(self, *a): pass
    def tls_set(self, **kw): self.tls = kw
    def max_queued_messages_set(self, n): pass
    def reconnect_delay_set(self, min_delay, max_delay): self.delays = (min_delay, max_delay)
    def connect_async(self, *a, **kw): pass
    def disconnect(self): pass
    def loop_stop(self): pass

    def loop_start(self):
        if self.connack is not None:
            self.on_connect(self, None, None, self.connack, None)

    def subscribe(self, topic, qos):
        self.mid += 1
        self.subscribed.append(topic)
        if self.suback is not None:
            self.on_subscribe(self, None, self.mid, [self.suback], None)
        return 0, self.mid

    def unsubscribe(self, topic):
        self.unsubscribed.append(topic)

    def publish(self, topic, payload, qos, retain, properties):
        self.published.append((topic, qos, retain, properties))
        return SimpleNamespace(rc=0)


def client(paho, **kw):
    return PahoMqttClient(
        MqttSettings("h", 1, "c", "u", "hunter2"),
        client_factory=lambda _: paho,
        properties_factory=lambda s: s,
        timeout=0.05,
        **kw,
    )


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


class PahoAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def test_connect_refused_or_silent_fails(self):
        for connack in (DENIED, None):
            with self.assertRaises(MqttError):
                await client(FakePaho(connack=connack)).connect()

    async def test_suback_required_and_refcounted(self):
        for suback in (DENIED, None):
            c = client(FakePaho(suback=suback))
            await c.connect()
            with self.assertRaises(MqttError):
                await c.subscribe("t", print)
            await c.close()
        paho = FakePaho()
        c = client(paho)
        await c.connect()
        h1, h2 = (lambda m: None), (lambda m: None)
        await c.subscribe("t", h1)
        await c.subscribe("t", h2)
        self.assertEqual(paho.subscribed, ["t"])
        await c.unsubscribe("t", h1)
        self.assertEqual(paho.unsubscribed, [])
        await c.unsubscribe("t", h2)
        self.assertEqual(paho.unsubscribed, ["t"])
        await c.close()

    async def test_publish_qos1_not_retained_and_refused_when_offline(self):
        paho = FakePaho()
        c = client(paho)
        self.assertFalse(c.publish("t", b"x", 5))
        await c.connect()
        self.assertTrue(c.publish("t", b"x", 5))
        self.assertEqual(paho.published, [("t", 1, False, 5)])
        self.assertFalse(c.publish("t", b"x" * 9000, 5))
        paho.on_disconnect(paho, None, None, OK, None)
        await settle()
        self.assertFalse(c.publish("t", b"x", 5))
        await c.close()

    async def test_bounded_inbound_queue_drops_oldest(self):
        paho, got = FakePaho(), []
        c = client(paho, queue_size=2)
        await c.connect()
        await c.subscribe("t", lambda m: got.append(m.payload))
        for n in range(5):
            c._enqueue(SimpleNamespace(topic="t", payload=str(n).encode()))
        await settle()
        self.assertEqual((got, c.dropped), ([b"3", b"4"], 3))
        await c.close()

    async def test_connection_events_are_logged_without_secrets(self):
        paho = FakePaho()
        c = client(paho)
        with self.assertLogs("sdio.mqtt", "INFO") as logs:
            await c.connect()
            paho.on_disconnect(paho, None, None, "keepalive timeout", None)
            await settle()
            paho.on_connect_fail(paho, None)
            paho.on_connect(paho, None, None, OK, None)
            await settle()
            await c.close()
        text = "\n".join(logs.output)
        for expected in ("connected h:1 (c)", "disconnected h:1 (c): keepalive timeout",
                         "connect attempt failed", "reconnected", "closing connection"):
            self.assertIn(expected, text)
        self.assertNotIn("hunter2", text)

    async def test_refused_connection_is_logged(self):
        with self.assertLogs("sdio.mqtt", "WARNING") as logs:
            with self.assertRaises(MqttError):
                await client(FakePaho(connack=DENIED)).connect()
        self.assertIn("connection refused", logs.output[0])

    def test_secrets_not_in_repr(self):
        self.assertNotIn("hunter2", repr(MqttSettings("h", 1, "c", "u", "hunter2")))
        self.assertNotIn("hunter2", repr(WampSettings("wss://x", "sdio", "b", "hunter2", "ca")))


class FakeSession:
    def __init__(self):
        self.calls, self.registered = [], []
        self.delay = 0.0

    async def register(self, handler, uri):
        self.registered.append(uri)

    async def call(self, uri, request):
        self.calls.append(uri)
        await asyncio.sleep(self.delay)
        return {}


class WampAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def test_exact_uris_timeout_and_no_session(self):
        wamp, session = AutobahnWampClient(B, timeout=0.05), FakeSession()
        with self.assertRaises(FederationError):
            await wamp.poll({})

        async def handler(request):
            return {}

        wamp.set_read_local(handler)
        await wamp.attach(session)
        await wamp.poll({"domain_id": A})
        self.assertEqual(session.calls, ["sdio.domain.b.poll"])
        self.assertEqual(session.registered, ["sdio.agent.b.read_local"])
        session.delay = 1
        with self.assertRaises(FederationError) as caught:
            await wamp.ack({})
        self.assertEqual(caught.exception.code, "sdio.error.timeout")

    async def test_ticket_is_the_default_login(self):
        from sdio_federated_iot.domain.wamp_client import _authentication

        settings = WampSettings("wss://x", "sdio", "intersection-b", "t", "ca")
        self.assertEqual(_authentication(settings), {"ticket": {"authid": "intersection-b", "ticket": "t"}})
        cra = WampSettings("wss://x", "sdio", "intersection-b", "t", "ca", authmethod="wampcra")
        self.assertIn("wampcra", _authentication(cra))

    async def test_plain_ws_refused(self):
        with self.assertRaises(FederationError):
            await AutobahnWampClient(B).connect(WampSettings("ws://x", "sdio", "b", "s", "ca"))


class SnapshotTest(unittest.IsolatedAsyncioTestCase):
    async def _rig(self):
        rig = Rig()
        await rig.agent.start_local()
        await rig.agent.register()
        rig.local.connected = True
        responder = SnapshotResponder(rig.agent, rig.local)
        await responder.start()
        # The fake agent is B, so it asks for A's resource.
        rig.federation.resources = [{"domain_id": A, "resource_id": "sensor-a", "capability": "vehicle-count",
                                      "schema": "traffic.observation.v1", "available": True}]
        rig.federation.snapshot_reply = observation(rig.clock, domain_id=A, resource_id="sensor-a")
        return rig, responder

    def _loopback(self, rig):
        original = rig.local.publish

        def publish(topic, payload, expiry):
            original(topic, payload, expiry)
            rig.local.deliver(topic, payload)
            return True

        rig.local.publish = publish

    async def test_correlated_reply_creates_no_route(self):
        rig, _ = await self._rig()
        self._loopback(rig)
        obs = await SnapshotRequester(B, rig.local, timeout=1).request(A)
        self.assertEqual(obs.resource_id, "sensor-a")
        self.assertEqual((rig.peers, rig.federation.acks), ([], []))

    async def test_error_and_timeout(self):
        rig, _ = await self._rig()
        self._loopback(rig)
        rig.federation.snapshot_error = FederationError("sdio.error.denied")
        with self.assertRaises(FederationError) as caught:
            await SnapshotRequester(B, rig.local, timeout=1).request(A)
        self.assertEqual(caught.exception.code, "sdio.error.denied")
        silent = FakeBus()
        with self.assertRaises(FederationError) as caught:
            await SnapshotRequester(B, silent, timeout=0.05).request(A)
        self.assertEqual(caught.exception.code, "sdio.error.timeout")
        self.assertEqual(silent.handlers, {})

    async def test_duplicate_request_answered_once(self):
        rig, responder = await self._rig()
        body = {"request_id": BOOT, "source_domain": A, "capability": "vehicle-count", "schema": "traffic.observation.v1"}
        rig.local.deliver(snapshot_request(B), body)
        rig.local.deliver(snapshot_request(B), body)
        await asyncio.gather(*responder.tasks)
        self.assertEqual(len(rig.local.published), 1)


if __name__ == "__main__":
    unittest.main()
