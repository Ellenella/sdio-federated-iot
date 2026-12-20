"""SAME-HOST: real Mosquitto brokers started by the test on 127.0.0.1.

The "peer" broker is a STAND-IN for Broker A (own TLS listener, ingress ACL); it is not A's broker,
so nothing here is multi-host evidence. Skipped when Mosquitto, Paho or Autobahn is missing.
"""

import asyncio
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from .support import A, B, HAVE_LIBS, ROOT, SECRET, UID, Coordinator, make_certs, obs, state

MOSQUITTO = next(
    (p for p in (shutil.which("mosquitto"), r"C:\Program Files\mosquitto\mosquitto.exe") if p and Path(p).is_file()),
    None,
)
READY = HAVE_LIBS and MOSQUITTO is not None
D = f"domains/{B}"
INGRESS = f"domains/{A}/federation/ingress/{B}"
PEER_ACL = f"""user peer-b
topic write {INGRESS}/#

user agent-a
topic read {INGRESS}/#
"""

if READY:
    import paho.mqtt.client as mqtt
    from autobahn.asyncio.websocket import WebSocketServerFactory


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def passwd(path: Path, users: dict[str, str]) -> None:
    exe = str(Path(MOSQUITTO).with_name("mosquitto_passwd.exe"))
    for i, (user, password) in enumerate(users.items()):
        subprocess.run([exe, "-b", *(["-c"] if i == 0 else []), str(path), user, password], check=True, capture_output=True)


class Broker:
    def __init__(self, directory: Path, name: str, acl: str, users: dict[str, str], tls: tuple[str, str, str] | None = None):
        self.port = free_port()
        acl_path = directory / f"{name}.acl"
        acl_path.write_text(acl, encoding="utf-8")
        passwd(directory / f"{name}.pw", users)
        lines = [f"listener {self.port} 127.0.0.1", "allow_anonymous false", f"password_file {directory / (name + '.pw')}",
                 f"acl_file {acl_path}", "persistence false"]
        if tls:
            lines += [f"cafile {tls[0]}", f"certfile {tls[1]}", f"keyfile {tls[2]}"]
        (directory / f"{name}.conf").write_text("\n".join(lines).replace("\\", "/"), encoding="utf-8")
        self.conf = directory / f"{name}.conf"
        self.log = open(directory / f"{name}.log", "a")
        self.start()

    def start(self) -> None:
        self.proc = subprocess.Popen([MOSQUITTO, "-c", str(self.conf)], stdout=self.log, stderr=self.log)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("test broker did not start")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(10)

    def close(self) -> None:
        self.stop()
        self.log.close()


def paho(user, password, port, ca=None, host="127.0.0.1"):
    got, ack = [], {}
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{user}-{time.monotonic_ns()}", protocol=mqtt.MQTTv5)
    c.username_pw_set(user, password)
    if ca:
        c.tls_set(ca_certs=ca)
    c.on_message = lambda cl, u, m: got.append((m.topic, m.payload))
    c.on_publish = lambda cl, u, mid, rc, p=None: ack.__setitem__(mid, rc)
    c.connect("localhost" if ca else host, port)  # TLS: name must match the certificate SAN
    c.loop_start()
    return c, got, ack


@unittest.skipUnless(READY, "Mosquitto, paho or autobahn not available")
class RealMosquittoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        cls.pw = {u: f"pw-{u}-{os.getpid()}" for u in ("sensor-b", "controller-b", "light-b", "agent-b", "requester-b")}
        cls.local = Broker(cls.dir, "local", (ROOT / "configs/mosquitto/broker-b.acl").read_text(encoding="utf-8"), cls.pw)
        cls.ca, crt, key = make_certs(str(cls.dir), "localhost")
        cls.peer_pw = {"peer-b": "pw-peer-b", "agent-a": "pw-agent-a"}
        cls.peer = Broker(cls.dir, "peer", PEER_ACL, cls.peer_pw, (cls.ca, crt, key))

    @classmethod
    def tearDownClass(cls):
        cls.local.close()
        cls.peer.close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def delivered(self, publisher, topic, readers):
        """Which readers receive a message published by `publisher` (ACL read access is enforced on delivery)."""
        clients = {r: paho(r, self.pw[r], self.local.port) for r in readers}
        for c, _, _ in clients.values():
            c.subscribe(f"{D}/#", 1)
        time.sleep(0.6)
        pub, _, _ = paho(publisher, self.pw[publisher], self.local.port)
        time.sleep(0.3)
        pub.publish(topic, b"{}", 1)
        time.sleep(0.8)
        result = {r: [t for t, _ in got] for r, (_, got, _) in clients.items()}
        for c, _, _ in [*clients.values(), (pub, 0, 0)]:
            c.loop_stop()
            c.disconnect()
        return result

    def publish_allowed(self, user, topic, port=None, ca=None, password=None):
        c, _, ack = paho(user, password or self.pw[user], port or self.local.port, ca)
        time.sleep(0.4)
        info = c.publish(topic, b"{}", 1)
        time.sleep(0.6)
        c.loop_stop()
        c.disconnect()
        return not ack[info.mid].is_failure

    def test_local_acl_publish_matrix(self):
        obs_t, req_t = f"{D}/resources/sensor-b/observations", f"{D}/requests/snapshot"
        inp, cmd = f"{D}/controllers/controller-b/inputs/upstream-traffic", f"{D}/actuators/light-b/commands"
        for user, topic, want in (
            ("sensor-b", obs_t, True), ("sensor-b", cmd, False),
            ("agent-b", f"{D}/responses/snapshot/x", True), ("agent-b", obs_t, False), ("agent-b", cmd, False),
            ("agent-b", f"domains/{A}/federation/ingress/x", False),
            ("requester-b", req_t, True), ("requester-b", inp, False), ("requester-b", cmd, False),
            ("controller-b", cmd, True), ("controller-b", inp, False),
            ("light-b", f"{D}/actuators/light-b/state", True), ("light-b", cmd, False),
        ):
            with self.subTest(user=user, topic=topic):
                self.assertEqual(self.publish_allowed(user, topic), want)

    def test_local_acl_delivery_and_anonymous(self):
        seen = self.delivered("sensor-b", f"{D}/resources/sensor-b/observations", ["agent-b", "controller-b", "requester-b", "sensor-b"])
        self.assertEqual(seen["agent-b"], [f"{D}/resources/sensor-b/observations"])
        self.assertEqual(seen["controller-b"], [f"{D}/resources/sensor-b/observations"])
        self.assertEqual(seen["requester-b"], [])  # SUBACK may say granted; nothing is delivered
        self.assertEqual(seen["sensor-b"], [])
        result = {}
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="anon", protocol=mqtt.MQTTv5)
        c.on_connect = lambda cl, u, f, rc, p=None: result.update(rc=rc)
        c.connect("127.0.0.1", self.local.port)
        c.loop_start()
        time.sleep(1)
        c.loop_stop()
        self.assertTrue(result["rc"].is_failure)

    def test_peer_standin_tls_and_ingress_acl(self):
        pw = self.peer_pw["peer-b"]
        ingress = f"{INGRESS}/{UID}/1"
        self.assertTrue(self.publish_allowed("peer-b", ingress, self.peer.port, self.ca, pw))
        for denied in (f"domains/{A}/controllers/controller-a/inputs/upstream-traffic",
                       f"domains/{A}/actuators/light-a/commands", f"domains/{A}/federation/ingress/other/{UID}/1"):
            with self.subTest(topic=denied):
                self.assertFalse(self.publish_allowed("peer-b", denied, self.peer.port, self.ca, pw))
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        c.tls_set(ca_certs=make_certs(tempfile.mkdtemp(), "localhost")[0])
        with self.assertRaises(ssl.SSLCertVerificationError):  # wrong CA must fail verification
            c.connect("localhost", self.peer.port)
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
        c.tls_set(ca_certs=self.ca)
        with self.assertRaises(ssl.SSLCertVerificationError):  # 127.0.0.1 is not in the certificate
            c.connect("127.0.0.1", self.peer.port)

    def test_agent_and_request_commands_against_real_brokers(self):
        """Real agent process: real local Mosquitto, real TLS peer stand-in, STUB WAMP coordinator."""
        asyncio.run(self._agent_flow())

    async def _agent_flow(self):
        import ssl as _ssl

        state.update(assign=True, acks=[], peer_port=self.peer.port)
        wamp_dir = self.dir / "wamp"
        wamp_dir.mkdir()
        ca, crt, key = make_certs(str(wamp_dir), "localhost")  # WAMP stub has its own CA
        ctx = _ssl.create_default_context(_ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(crt, key)
        factory = WebSocketServerFactory(protocols=["wamp.2.json"])
        factory.protocol = Coordinator
        wamp = await asyncio.get_running_loop().create_server(factory, "127.0.0.1", 0, ssl=ctx)
        cfg = (ROOT / "configs/domain-b.example.yaml").read_text(encoding="utf-8")
        for old, new in (("local_port: 1883", f"local_port: {self.local.port}"), ("intersection-a.lab", "localhost"),
                         ("port: 8883", f"port: {self.peer.port}"),
                         ("sdio-mgmt.lab:8443", f"localhost:{wamp.sockets[0].getsockname()[1]}")):
            cfg = cfg.replace(old, new)
        (self.dir / "b.yaml").write_text(cfg, encoding="utf-8")
        both_ca = self.dir / "ca-bundle.pem"
        both_ca.write_bytes(Path(self.ca).read_bytes() + Path(ca).read_bytes())
        def secret_file(name, text):
            (self.dir / name).write_text(text, encoding="utf-8")
            return str(self.dir / name)

        def creds(user, password):
            return secret_file(f"{user}.json", json.dumps({"username": user, "password": password}))

        env = dict(os.environ, AGENT_MQTT_CREDENTIALS=creds("agent-b", self.pw["agent-b"]),
                   REQUESTER_MQTT_CREDENTIALS=creds("requester-b", self.pw["requester-b"]),
                   PEER_B_MQTT_CREDENTIALS=creds("peer-b", self.peer_pw["peer-b"]),
                   WAMP_SECRET=secret_file("wamp.secret", SECRET), LAB_CA_PATH=str(both_ca),
                   PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1")
        reader, got, _ = paho("agent-a", self.peer_pw["agent-a"], self.peer.port, self.ca)
        reader.subscribe(f"{INGRESS}/#", 1)
        sensor, _, _ = paho("sensor-b", self.pw["sensor-b"], self.local.port)
        log = open(self.dir / "agent.log", "w")
        agent = await asyncio.create_subprocess_exec(sys.executable, "-m", "sdio_federated_iot.domain.agent", "--config",
                                                     str(self.dir / "b.yaml"), env=env, stdout=log, stderr=log)
        try:
            self.assertTrue(await self._until(lambda: "install" in state["acks"]), "route not installed/ACKed")
            sensor.publish(f"{D}/resources/sensor-b/observations", json.dumps(obs(B, "sensor-b", 1)), 1)
            self.assertTrue(await self._until(lambda: got, 5), "observation did not reach the peer stand-in")
            self.assertEqual(got[0][0], f"{INGRESS}/{UID}/1")
            self.assertEqual(json.loads(got[0][1])["observation"]["sequence"], 1)
            request = await asyncio.create_subprocess_exec(sys.executable, "-m", "sdio_federated_iot.domain.request", "--config",
                                                           str(self.dir / "b.yaml"), "--source", A, env=env,
                                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out, err = await asyncio.wait_for(request.communicate(), 30)
            self.assertEqual(request.returncode, 0, err.decode()[-500:])
            self.assertEqual(json.loads(out)["resource_id"], "sensor-a")
            state["assign"] = False
            self.assertTrue(await self._until(lambda: "remove" in state["acks"], 10), "removal not ACKed")
            count = len(got)
            await asyncio.sleep(0.5)
            sensor.publish(f"{D}/resources/sensor-b/observations", json.dumps(obs(B, "sensor-b", 2)), 1)
            await asyncio.sleep(1)
            self.assertEqual(len(got), count, "forwarded after removal")
        finally:
            agent.terminate()
            await agent.wait()
            log.close()
            for c in (reader, sensor):
                c.loop_stop()
                c.disconnect()
            wamp.close()
        text = (self.dir / "agent.log").read_text()
        self.assertNotIn(SECRET, text)
        self.assertNotIn("pw-", text)

    @staticmethod
    async def _until(cond, seconds=30):
        for _ in range(int(seconds * 10)):
            if cond():
                return True
            await asyncio.sleep(0.1)
        return False


if __name__ == "__main__":
    unittest.main()
