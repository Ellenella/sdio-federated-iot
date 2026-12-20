"""Gate 2 MQTT ACL smoke test, verified BY DELIVERY (not by SUBACK/PUBACK).

Mosquitto accepts a forbidden QoS-1 publish (PUBACK) and silently drops it,
and may grant a forbidden SUBSCRIBE, so the only reliable check is whether an
authorized subscriber actually receives a unique marker (Windows B finding).

Modes (credentials via reference env vars, see ``common.secrets``):

  local    On Windows A: every local role publishes markers to allowed and
           forbidden topics; an authorized observer reports what arrived.
           Also checks anonymous and wrong-password connections fail.
  observe  On Windows A: agent-a listens on B's ingress prefix and the stable
           input for --seconds and prints every marker it sees.
  peer     On Windows B: peer-b (TLS, CA-pinned, hostname-checked) publishes
           one allowed ingress marker and forbidden markers, subscribes to
           everything it might read, and reports what it received (must be
           nothing). Compare its printed markers with ``observe`` on A.

Example (A):  python -m sdio_federated_iot.evaluation.broker_smoke local --config configs/domain-a.yaml
Example (B):  python -m sdio_federated_iot.evaluation.broker_smoke peer --config configs/domain-b.yaml

Credentials: sensor/controller/light use the process refs
``<mqtt.local_credential_ref>_<ROLE>``; agent and requester use
``mqtt.agent_credential_ref`` / ``mqtt.requester_credential_ref`` when set,
else ``..._AGENT`` / ``..._REQUESTER``; peer mode uses ``peers.<domain>``.
Use disposable test identities (spec §11.1).

Output is one JSON object per line; no secrets are printed.
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..common.config import DomainConfig, load_domain_config
from ..common.secrets import MqttCredentials, SecretError, resolve_mqtt_credentials, resolve_path, role_ref
from ..common.topics import (
    input_status,
    light_command,
    light_state,
    local_input,
    local_observation,
    peer_ingress,
    snapshot_request,
    snapshot_response,
)

DELIVERY_WAIT_SECONDS = 1.5
CONNECT_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class Probe:
    """``publisher`` writes to ``topic``; ``observer`` (allowed to read it) watches."""

    name: str
    publisher: str
    observer: str
    topic: str
    expect_delivered: bool


def local_matrix(config: DomainConfig) -> list[Probe]:
    d, slot, ctl = config.domain_id, config.remote_slot, config.controller_id
    obs = local_observation(d, config.sensor_id)
    inp = local_input(d, slot, ctl)
    status = input_status(d, slot, ctl)
    cmd = light_command(d, config.light_id)
    state = light_state(d, config.light_id)
    req = snapshot_request(d)
    resp = snapshot_response(d, str(uuid.UUID(int=1)))
    return [
        Probe("sensor writes own observation", "sensor", "controller", obs, True),
        Probe("sensor forges stable input", "sensor", "controller", inp, False),
        Probe("sensor forges light command", "sensor", "light", cmd, False),
        Probe("controller commands own light", "controller", "light", cmd, True),
        Probe("controller forges stable input", "controller", "controller", inp, False),
        Probe("controller forges observation", "controller", "agent", obs, False),
        Probe("light writes own state", "light", "controller", state, True),
        Probe("light forges own command", "light", "light", cmd, False),
        Probe("agent writes stable input", "agent", "controller", inp, True),
        Probe("agent writes input status", "agent", "controller", status, True),
        Probe("agent forges light command", "agent", "light", cmd, False),
        Probe("requester sends snapshot request", "requester", "agent", req, True),
        Probe("requester forges stable input", "requester", "controller", inp, False),
        Probe("agent answers snapshot", "agent", "requester", resp, True),
    ]


def role_usernames(config: DomainConfig) -> dict[str, str]:
    suffix = config.domain_id.rsplit("-", 1)[1]
    return {
        "sensor": config.sensor_id,
        "controller": config.controller_id,
        "light": config.light_id,
        "agent": f"agent-{suffix}",
        "requester": f"requester-{suffix}",
    }


def verdict(probe: Probe, delivered: bool) -> dict:
    return {"probe": probe.name, "topic": probe.topic, "expected": probe.expect_delivered,
            "delivered": delivered, "pass": delivered == probe.expect_delivered}


# --- thin synchronous Paho wrapper (test tooling, not the app adapter) ----


class SmokeClient:
    def __init__(self, *, client_id: str, creds: MqttCredentials | None, host: str, port: int,
                 ca_path: Path | None = None) -> None:
        import paho.mqtt.client as mqtt

        self._mqtt = mqtt
        self.client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=client_id, protocol=mqtt.MQTTv5)
        if creds is not None:
            self.client.username_pw_set(creds.username, creds.password)
        if ca_path is not None:
            self.client.tls_set(ca_certs=str(ca_path), cert_reqs=ssl.CERT_REQUIRED,
                                tls_version=ssl.PROTOCOL_TLS_CLIENT)
            self.client.tls_insecure_set(False)
        self._host, self._port = host, port
        self.connected = threading.Event()
        self.connect_reason: str | None = None
        self.received: list[tuple[str, bytes]] = []
        self._lock = threading.Lock()
        self._subacks: dict[int, threading.Event] = {}
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_subscribe = self._on_subscribe

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        self.connect_reason = str(reason_code)
        if not reason_code.is_failure:
            self.connected.set()

    def _on_message(self, client, userdata, message) -> None:
        with self._lock:
            self.received.append((message.topic, bytes(message.payload)))

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties) -> None:
        event = self._subacks.get(mid)
        if event is not None:
            event.set()

    def connect(self) -> bool:
        try:
            self.client.connect(self._host, self._port, keepalive=30)
        except (OSError, ssl.SSLError) as exc:
            self.connect_reason = type(exc).__name__
            return False
        self.client.loop_start()
        ok = self.connected.wait(CONNECT_TIMEOUT_SECONDS)
        if not ok:
            self.close()
        return ok

    def subscribe(self, topic: str) -> None:
        result, mid = self.client.subscribe(topic, qos=1)
        event = self._subacks.setdefault(mid, threading.Event())
        event.wait(CONNECT_TIMEOUT_SECONDS)

    def publish(self, topic: str, payload: bytes) -> None:
        self.client.publish(topic, payload, qos=1, retain=False).wait_for_publish(CONNECT_TIMEOUT_SECONDS)

    def saw(self, marker: bytes) -> bool:
        with self._lock:
            return any(marker in payload for _, payload in self.received)

    def close(self) -> None:
        self.client.loop_stop()
        self.client.disconnect()


def marker(name: str) -> bytes:
    return json.dumps({"smoke": name, "nonce": uuid.uuid4().hex}).encode()


def run_local(config: DomainConfig, creds_for: Callable[[str], MqttCredentials],
              emit: Callable[[dict], None]) -> bool:
    host, port = config.mqtt.local_host, config.mqtt.local_port
    clients: dict[str, SmokeClient] = {}
    ok = True
    try:
        for role in role_usernames(config):
            c = SmokeClient(client_id=f"smoke-{role}-{uuid.uuid4().hex[:6]}", creds=creds_for(role),
                            host=host, port=port)
            if not c.connect():
                emit({"check": f"connect {role}", "pass": False, "reason": c.connect_reason})
                return False
            clients[role] = c
        for probe in local_matrix(config):
            clients[probe.observer].subscribe(probe.topic)
        for probe in local_matrix(config):
            m = marker(probe.name)
            clients[probe.publisher].publish(probe.topic, m)
            time.sleep(DELIVERY_WAIT_SECONDS)
            result = verdict(probe, clients[probe.observer].saw(m))
            ok &= result["pass"]
            emit(result)
    finally:
        for c in clients.values():
            c.close()
    anonymous = SmokeClient(client_id="smoke-anon", creds=None, host=host, port=port)
    refused = not anonymous.connect()
    if not refused:
        anonymous.close()
    emit({"check": "anonymous connect refused", "pass": refused})
    real = creds_for("sensor")
    wrong = SmokeClient(client_id="smoke-wrongpw", creds=MqttCredentials(real.username, real.password + "-wrong"),
                        host=host, port=port)
    refused_pw = not wrong.connect()
    if not refused_pw:
        wrong.close()
    emit({"check": "wrong password refused", "pass": refused_pw})
    return ok and refused and refused_pw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate 2 MQTT ACL smoke test (by delivery)")
    parser.add_argument("mode", choices=["local", "observe", "peer"])
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--ref-prefix", help="credential ref prefix (default mqtt.local_credential_ref)")
    parser.add_argument("--peer-domain", default="intersection-a", help="peer mode: target domain")
    parser.add_argument("--seconds", type=float, default=60.0, help="observe mode duration")
    args = parser.parse_args(argv)
    config = load_domain_config(args.config)
    emit = lambda obj: print(json.dumps(obj), flush=True)  # noqa: E731
    prefix = args.ref_prefix or config.mqtt.local_credential_ref
    users = role_usernames(config)

    def creds_for(role: str) -> MqttCredentials:
        ref = {"agent": config.mqtt.agent_credential_ref,
               "requester": config.mqtt.requester_credential_ref}.get(role) if not args.ref_prefix else None
        return resolve_mqtt_credentials(ref or role_ref(prefix, role), expected_username=users[role])

    try:
        if args.mode == "local":
            return 0 if run_local(config, creds_for, emit) else 1
        if args.mode == "observe":
            c = SmokeClient(client_id="smoke-observer", creds=creds_for("agent"),
                            host=config.mqtt.local_host, port=config.mqtt.local_port)
            if not c.connect():
                emit({"check": "observer connect", "pass": False, "reason": c.connect_reason})
                return 1
            src = "intersection-b" if config.domain_id == "intersection-a" else "intersection-a"
            c.subscribe(f"domains/{config.domain_id}/federation/ingress/{src}/#")
            emit({"observing": True, "seconds": args.seconds})
            deadline = time.monotonic() + args.seconds
            seen = 0
            while time.monotonic() < deadline:
                time.sleep(0.2)
                with c._lock:
                    new = c.received[seen:]
                    seen = len(c.received)
                for topic, payload in new:
                    emit({"received_on": topic, "payload": payload.decode("utf-8", "replace")[:200]})
            c.close()
            return 0
        # peer mode: run on the SOURCE domain's PC with its trusted peers config.
        peer = config.peers.get(args.peer_domain)
        if peer is None:
            emit({"check": "peer config", "pass": False, "reason": f"no peers.{args.peer_domain}"})
            return 1
        creds = resolve_mqtt_credentials(peer.credential_ref, expected_username=peer.identity)
        ca = resolve_path(peer.ca_ref)
        c = SmokeClient(client_id=f"smoke-{peer.identity}", creds=creds, host=peer.host,
                        port=peer.port, ca_path=ca)
        if not c.connect():
            emit({"check": f"TLS connect {peer.host}:{peer.port} as {peer.identity}", "pass": False,
                  "reason": c.connect_reason})
            return 1
        target = args.peer_domain
        for topic in (f"domains/{target}/#", "#"):
            c.subscribe(topic)  # must not yield any delivery (peer reads nothing)
        allowed = peer_ingress(target, config.domain_id, "smoke-" + uuid.uuid4().hex[:8], 1)
        forbidden = {
            "stable input": local_input(target, config.remote_slot),
            "light command": light_command(target, "light-a" if target == "intersection-a" else "light-b"),
            "other source prefix": allowed.replace(f"/{config.domain_id}/", "/intersection-c/"),
        }
        m = marker("peer allowed ingress")
        c.publish(allowed, m)
        emit({"published": "allowed ingress (should appear in A's observe output)", "topic": allowed,
              "marker": m.decode()})
        for name, topic in forbidden.items():
            mk = marker(f"peer forbidden {name}")
            c.publish(topic, mk)
            emit({"published": f"FORBIDDEN {name} (must NOT appear on A)", "topic": topic, "marker": mk.decode()})
        time.sleep(DELIVERY_WAIT_SECONDS * 2)
        leaked = len(c.received)
        c.close()
        emit({"check": "peer identity reads nothing", "pass": leaked == 0, "messages_received": leaked})
        return 0 if leaked == 0 else 1
    except SecretError as exc:
        emit({"check": "credentials", "pass": False, "reason": str(exc)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
