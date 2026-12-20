"""SAME-HOST: real Paho and Autobahn against loopback stubs (not Mosquitto, Crossbar or any LAN host)."""

import asyncio
import ssl
import tempfile
import unittest

from .support import HAVE_LIBS, SECRET, Router, Stub, make_certs

if HAVE_LIBS:
    import paho.mqtt  # noqa: F401
    from autobahn.asyncio.websocket import WebSocketServerFactory

    from sdio_federated_iot.domain.mqtt_client import MqttError, MqttSettings, PahoMqttClient
    from sdio_federated_iot.domain.wamp_client import AutobahnWampClient, FederationError, WampSettings


@unittest.skipUnless(HAVE_LIBS, "paho/autobahn/cryptography not installed")
class MqttLoopbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stub = Stub()
        await self.stub.start()
        self.addAsyncCleanup(self.stub.stop)

    def client(self, port=None, **kw):
        return PahoMqttClient(MqttSettings("127.0.0.1", port or self.stub.port, "t", **kw), timeout=3)

    async def test_round_trip_not_retained_with_expiry(self):
        c = self.client(username="u", password="p")
        got = asyncio.Queue()
        await c.connect()
        self.addAsyncCleanup(c.close)
        await c.subscribe("t/x", got.put_nowait)
        self.assertTrue(c.publish("t/x", b"hi", 5))
        self.assertEqual((await asyncio.wait_for(got.get(), 3)).payload, b"hi")
        _, _, retain, props = self.stub.published[0]
        self.assertEqual(retain, 0)
        self.assertEqual(props, b"\x02\x00\x00\x00\x05")

    async def test_reconnect_restores_subscriptions_and_refuses_offline_publish(self):
        c = self.client()
        await c.connect()
        self.addAsyncCleanup(c.close)
        await c.subscribe("t/y", print)
        port = self.stub.port
        await self.stub.stop()
        for _ in range(50):
            if not c.is_connected():
                break
            await asyncio.sleep(0.1)
        self.assertFalse(c.is_connected())
        self.assertFalse(c.publish("t/y", b"x", 5))
        again = Stub()
        await again.start(port)
        self.addAsyncCleanup(again.stop)
        for _ in range(150):
            if again.subs:
                break
            await asyncio.sleep(0.1)
        self.assertEqual(again.subs, ["t/y"])

    async def test_denied_suback_and_refused_connack_and_no_listener(self):
        bad = Stub(suback=0x87)
        await bad.start()
        self.addAsyncCleanup(bad.stop)
        c = self.client(bad.port)
        await c.connect()
        self.addAsyncCleanup(c.close)
        with self.assertRaises(MqttError):
            await c.subscribe("t/z", print)
        refused = Stub(connack=0x87)
        await refused.start()
        self.addAsyncCleanup(refused.stop)
        with self.assertRaises(MqttError):
            await self.client(refused.port).connect()
        with self.assertRaises(MqttError):
            await PahoMqttClient(MqttSettings("127.0.0.1", 1, "n"), timeout=2).connect()


@unittest.skipUnless(HAVE_LIBS, "paho/autobahn/cryptography not installed")
class WampLoopbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        Router.live, Router.regs, Router.yields = [], {}, {}
        self.dir = tempfile.mkdtemp()
        self.ca, crt, key = make_certs(self.dir, "localhost")
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(crt, key)
        factory = WebSocketServerFactory(protocols=["wamp.2.json"])
        factory.protocol = Router
        self.server = await asyncio.get_running_loop().create_server(factory, "127.0.0.1", 0, ssl=ctx)
        self.addAsyncCleanup(self._stop_server)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"wss://localhost:{self.port}/ws"

    async def _stop_server(self):
        self.server.close()

    async def code(self, coro):
        try:
            await coro
        except FederationError as exc:
            return exc.code

    async def test_join_call_register_rejoin_close(self):
        client = AutobahnWampClient("intersection-b", timeout=1.0, contract="spec")
        lost = []
        client.on_session_lost = lambda: lost.append(1)

        async def read_local(req):
            if req.get("bad"):
                raise FederationError("sdio.error.forbidden")
            return {"ok": req}

        client.set_read_local(read_local)
        await client.connect(WampSettings(self.url, "sdio", "domain-b", SECRET, self.ca, authmethod="wampcra"))
        self.assertEqual(list(Router.regs), ["sdio.agent.b.read_local"])
        self.assertEqual(await client.poll({"a": 1}), {"echo": {"a": 1}})
        self.assertEqual(await self.code(client.ack({})), "sdio.error.stale_session")
        self.assertEqual(await self.code(client.discover({})), "sdio.error.invalid")
        self.assertEqual(await self.code(client.snapshot({})), "sdio.error.timeout")
        ok = await Router.live[-1].invoke(1, {"x": 2})
        self.assertEqual(ok[3], [{"ok": {"x": 2}}])
        err = await Router.live[-1].invoke(2, {"bad": True})
        self.assertEqual(err[4], "sdio.error.forbidden")
        Router.live[-1].transport.abort()
        for _ in range(50):
            if lost:
                break
            await asyncio.sleep(0.1)
        self.assertTrue(lost)
        await asyncio.wait_for(client.joined.wait(), 15)
        await asyncio.wait_for(client.close(), 5)
        count = len(Router.live)
        await asyncio.sleep(3)
        self.assertEqual(len(Router.live), count)  # no reconnect after close

    async def test_bad_trust_hostname_or_secret_fail_and_stop_retrying(self):
        other_ca = make_certs(tempfile.mkdtemp(), "localhost")[0]
        for url, ca, secret in (
            (self.url, other_ca, SECRET),
            (f"wss://127.0.0.1:{self.port}/ws", self.ca, SECRET),
            (self.url, self.ca, "wrong"),
        ):
            client = AutobahnWampClient("intersection-b", timeout=0.6, contract="spec")
            with self.assertRaises(FederationError):
                await client.connect(WampSettings(url, "sdio", "domain-b", secret, ca, authmethod="wampcra"))
            self.assertFalse(client.joined.is_set())
        count = len(Router.live)
        await asyncio.sleep(3)
        self.assertEqual(len(Router.live), count)


if __name__ == "__main__":
    unittest.main()
