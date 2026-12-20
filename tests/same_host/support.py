"""Same-host test support: loopback stubs and certificates. NOT Mosquitto/Crossbar/Broker A.

Everything here runs on 127.0.0.1 inside one test process and is labelled
SAME-HOST evidence only.
"""

import asyncio
import base64
import datetime
import hashlib
import hmac
import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

try:
    from autobahn.asyncio.websocket import WebSocketServerFactory, WebSocketServerProtocol
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    HAVE_LIBS = True
except ImportError:  # dependencies live in the project .venv
    HAVE_LIBS = False
    WebSocketServerProtocol = object

from sdio_federated_iot.common.topics import peer_ingress as ingress_topic  # noqa: E402

A, B, UID = "intersection-a", "intersection-b", "a3c95c21-6ea4-4fa2-b38c-142b78132968"
SESSION = "00000000-0000-4000-8000-000000000001"


def varint(n):
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (128 if n else 0))
        if not n: return bytes(out)

def packet(head, body): return bytes([head]) + varint(len(body)) + body

class Stub:
    def __init__(self, connack=0, suback=1):
        self.connack, self.suback, self.subs, self.writers, self.published = connack, suback, [], [], []
    async def start(self, port=0):
        self.server = await asyncio.start_server(self.client, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]
    async def stop(self):
        self.server.close()
        for w in self.writers: w.close()
    async def client(self, r, w):
        self.writers.append(w)
        try:
            while True:
                head = (await r.readexactly(1))[0]
                n = shift = 0
                while True:
                    b = (await r.readexactly(1))[0]; n |= (b & 127) << shift; shift += 7
                    if not b & 128: break
                body = await r.readexactly(n); kind = head >> 4
                if kind == 1: w.write(packet(0x20, bytes([0, self.connack, 0])))
                elif kind == 8:
                    mid = body[:2]; p = 3 + body[2]; tl = int.from_bytes(body[p:p+2], "big")
                    self.subs.append(body[p+2:p+2+tl].decode())
                    w.write(packet(0x90, mid + b"\x00" + bytes([self.suback])))
                elif kind == 10: w.write(packet(0xB0, body[:2] + b"\x00\x00"))
                elif kind == 3:
                    tl = int.from_bytes(body[:2], "big"); topic = body[2:2+tl]; p = 2 + tl
                    mid = body[p:p+2]; p += 2; pl = body[p]; props = body[p+1:p+1+pl]; payload = body[p+1+pl:]
                    self.published.append((topic.decode(), payload, head & 1, props))
                    w.write(packet(0x40, mid))
                    if topic.decode() in self.subs:
                        w.write(packet(0x30, body[:2] + topic + b"\x00" + payload))
                elif kind == 12: w.write(packet(0xD0, b""))
                elif kind == 14: break
        except (asyncio.IncompleteReadError, ConnectionError): pass
        finally: w.close()



SECRET = "smoke-only"

def make_certs(d, host):
    now = datetime.datetime.now(datetime.timezone.utc); day = datetime.timedelta(days=1)
    name = lambda n: x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)])
    cak, k = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    def build(sub, key, ca):
        b = (x509.CertificateBuilder().subject_name(name(sub)).issuer_name(name("smoke-ca")).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - day).not_valid_after(now + day)
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(cak.public_key()), False))
        if ca:
            b = b.add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
        else:
            b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
        return b.sign(cak, hashes.SHA256())
    paths = [os.path.join(d, n) for n in ("ca.pem", "srv.pem", "srv.key")]
    pem = serialization.Encoding.PEM
    Path(paths[0]).write_bytes(build("smoke-ca", cak, True).public_bytes(pem))
    Path(paths[1]).write_bytes(build(host, k, False).public_bytes(pem))
    Path(paths[2]).write_bytes(k.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return paths

class Router(WebSocketServerProtocol):
    live, regs, yields = [], {}, {}
    def onConnect(self, request): return "wamp.2.json"
    def onOpen(self): Router.live.append(self)
    def send(self, msg): self.sendMessage(json.dumps(msg).encode(), False)
    def onMessage(self, payload, isBinary):
        m = json.loads(payload); t = m[0]
        if t == 1:
            self.authid = m[2].get("authid")
            self.challenge = json.dumps({"n": os.urandom(8).hex()})
            self.send([4, "wampcra", {"challenge": self.challenge}])
        elif t == 5:
            want = base64.b64encode(hmac.new(SECRET.encode(), self.challenge.encode(), hashlib.sha256).digest()).decode()
            if m[1] != want: self.send([3, {}, "wamp.error.not_authorized"])
            else: self.send([2, 1234, {"roles": {"dealer": {}, "broker": {}}, "authid": self.authid, "authrole": "r"}])
        elif t == 64:
            Router.regs[m[3]] = 77; self.send([65, m[1], 77])
        elif t == 48:
            proc = m[3]
            if proc.endswith(".poll"): self.send([50, m[1], {}, [{"echo": m[4][0]}]])
            elif proc.endswith(".ack"): self.send([8, 48, m[1], {}, "sdio.error.stale_session"])
            elif proc.endswith(".discover"): self.send([50, m[1], {}, [[1]]])
            # register / snapshot: never answer, to exercise the timeout
        elif t in (70, 8):
            Router.yields.pop(m[1] if t == 70 else m[2]).set_result(m)
        elif t == 6: self.send([6, {}, "wamp.close.goodbye_and_out"])
    async def invoke(self, req, args):
        fut = asyncio.get_running_loop().create_future(); Router.yields[req] = fut
        self.send([68, req, 77, {}, [args]])
        return await asyncio.wait_for(fut, 3)


class RoutingStub(Stub):
    """Delivers each publish to every subscribed connection."""
    async def client(self, r, w):
        mine = set(); self.conns = getattr(self, "conns", {}); self.conns[w] = mine
        try:
            while True:
                head = (await r.readexactly(1))[0]; n = shift = 0
                while True:
                    b = (await r.readexactly(1))[0]; n |= (b & 127) << shift; shift += 7
                    if not b & 128: break
                body = await r.readexactly(n); kind = head >> 4
                if kind == 1: w.write(packet(0x20, b"\x00\x00\x00"))
                elif kind == 8:
                    p = 3 + body[2]; tl = int.from_bytes(body[p:p+2], "big"); mine.add(body[p+2:p+2+tl].decode())
                    w.write(packet(0x90, body[:2] + b"\x00\x01"))
                elif kind == 10: w.write(packet(0xB0, body[:2] + b"\x00\x00"))
                elif kind == 3:
                    tl = int.from_bytes(body[:2], "big"); topic = body[2:2+tl].decode(); p = 2 + tl
                    mid = body[p:p+2]; p += 2; payload = body[p+1+body[p]:]
                    self.published.append((topic, payload)); w.write(packet(0x40, mid))
                    for other, topics in list(self.conns.items()):
                        if topic in topics: other.write(packet(0x30, body[:2+tl] + b"\x00" + payload))
                elif kind == 12: w.write(packet(0xD0, b""))
                elif kind == 14: break
        except (asyncio.IncompleteReadError, ConnectionError): pass
        finally: self.conns.pop(w, None); w.close()


def obs(domain, sensor, seq):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return {"schema": "traffic.observation.v1", "resource_id": sensor, "domain_id": domain, "boot_id": str(uuid.UUID(int=1)),
            "sequence": seq, "observed_at": now, "vehicle_count": 25, "traffic_density": "HIGH"}

state = {"assign": True, "acks": [], "peer_port": 0}


class Coordinator(Router):
    def onMessage(self, payload, isBinary):
        m = json.loads(payload)
        if m[0] != 48: return super().onMessage(payload, isBinary)
        req, verb, arg = m[1], m[3].rsplit(".", 1)[1], m[4][0]
        if verb == "register": res = {"session_id": SESSION, "poll_interval_seconds": 1}
        elif verb == "poll":
            res = {"session_id": SESSION, "assignments": [{
                "uid": UID, "generation": 1, "revision": 1, "role": "source", "source_domain": B, "source_resource": "sensor-b",
                "target_domain": A, "target_slot": "upstream-traffic", "schema": "traffic.observation.v1",
                "source_topic": f"domains/{B}/resources/sensor-b/observations",
                "peer_endpoint": {"host": "localhost", "port": state["peer_port"]},
                "ingress_topic": ingress_topic(A, B, UID, 1), "max_age_seconds": 5, "lease_seconds": 8}] if state["assign"] else []}
        elif verb == "ack": state["acks"].append(arg["operation"]); res = {}
        elif verb == "discover": res = {"resources": [{"domain_id": A, "resource_id": "sensor-a", "capability": "vehicle-count",
                                                   "schema": "traffic.observation.v1", "available": True}]}
        else: res = {"request_id": arg["request_id"], "observation": obs(A, "sensor-a", 1)}
        self.send([50, req, {}, [res]])

