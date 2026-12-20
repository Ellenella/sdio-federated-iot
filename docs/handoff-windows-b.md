## Handoff — Windows B -> Windows A and Ubuntu (2026-12-17)

## Update 2026-12-20 — merged with Windows A's `main` (3a48013)

This section replaces the older statements below about provisional models, `DestinationPort`, config reference names, packaging and test counts.

- B now imports A's `common/` models, topics, clock, config, secrets and errors. The provisional copies in `forwarder.py` are gone.
- Destination role: `runtime.py` wires A's `DestinationEndpoint`; the agent calls `begin_session`, `apply_poll` (poll-start time), `sweep_once` and `route_health`. Session change follows A's dormant-route behaviour (contract C7).
- A's seam `connect_local_bus` is in `mqtt_client.py` (`LocalBus`). Its `publish` raises `UnavailableError` when not connected.
- Source install/remove ACKs now include `role` and `reason` (A's `Ack` model).
- Config references are A's names (`AGENT_MQTT_CREDENTIALS`, `REQUESTER_MQTT_CREDENTIALS`, `PEER_B_MQTT_CREDENTIALS`, `WAMP_SECRET`, `LAB_CA_PATH`); each variable holds a file path.
- One A-owned test changed: `test_missing_adapter_is_reported_cleanly` now removes the adapter function to simulate its absence, since B's adapter is present.
- Tests on native B: `pytest` with `PYTHONPATH=src` gives 461 passed, 1 skipped (isolated/mock and same-host only). Still no LAN, Broker A, Crossbar or Ubuntu evidence.
- pydantic and pytest are installed in B's `.venv`.
- Open: destination role has no broker-level test on B yet (only A's in-process tests), and no test for Paho QoS 1 retransmit at the destination.

## Earlier handoff (before the merge)

- Environment: native Windows B (`intersection-b`), Python 3.12.16, Mosquitto 2.1.4. No commit: the project is not its own Git repository and all files are uncommitted.
- Profile: **isolated/mock plus same-host only**. No LAN, two-host, Ubuntu or Broker A test. No R01–R10 or E1–E4 claim.

## 1. Files created or changed

- `src/sdio_federated_iot/domain/`: `mqtt_client.py`, `wamp_client.py`, `forwarder.py`, `agent.py`, `request.py`, `runtime.py` (`runtime.py` is a temporary loader and wiring).
- `configs/domain-b.example.yaml`, `configs/mosquitto/broker-b.example.conf`, `configs/mosquitto/broker-b.acl`, `configs/.gitignore`.
- `tests/unit/` (`fakes.py`, adapter, agent, forwarding, runtime tests).
- Nothing outside B's ownership was edited. `forwarder.py` holds PROVISIONAL models, topics and clock to replace with A's `common/`.
- Commands: `python -m sdio_federated_iot.domain.agent --config <file>` and `python -m sdio_federated_iot.domain.request --config <file> --source intersection-a` (use the project `.venv`, `PYTHONPATH=src`).

## 2. Interfaces B expects from the other environments

**From Windows A**
- `common/` models, topic builders, clock and config loader, which replace the provisional ones.
- `DestinationPort`: `install_destination(assignment, *, deadline, session_id) -> bool`, `revoke(uid, revision)`, `route_health() -> list[dict]` (proposed, not agreed).
- Broker A: TLS listener on 8883, identity `peer-b` allowed only to write `domains/intersection-a/federation/ingress/intersection-b/#`.
- Sensor, controller and light for B (B has no local simulator).

**From Ubuntu** (WAMP over WSS, realm `sdio`)
- Calls B makes: `sdio.domain.b.register|poll|ack|discover|snapshot`.
- Procedure B registers: `sdio.agent.b.read_local` (argument `{resource_id, request_id}`, reply `{request_id, observation}`).
- Poll reply `{session_id, assignments[]}` with the flat section 8.2 assignment fields.

## 3. Config keys and endpoint placeholders

`configs/domain-b.example.yaml`. Values ending `_ref` are NAMES of environment variables; secrets are never in the file.

| Key | Placeholder / value |
|---|---|
| `domain_id`, `sensor_id`, `remote_input_id` | `intersection-b`, `sensor-b`, `controller-b-remote-input` |
| `mqtt.local_host` / `local_port` | `127.0.0.1` / `1883` (loopback only, enforced) |
| `mqtt.agent_credential_ref` / `requester_credential_ref` | `LOCAL_MQTT_AGENT_B` / `LOCAL_MQTT_REQUESTER_B` (users `agent-b`, `requester-b`) |
| `peers.intersection-a.host` / `port` | `intersection-a.lab` / `8883` (A is `10.99.201.82` today; must match the certificate SAN) |
| `peers.intersection-a.identity` / `credential_ref` / `ca_ref` | `peer-b` / `PEER_MQTT_PEER_B` / `LAB_CA_PATH` |
| `wamp.url` | `wss://sdio-mgmt.lab:8443/ws` (proposed, unconfirmed) |
| `wamp.realm` / `authid` / `secret_ref` / `ca_ref` | `sdio` / `intersection-b` / `WAMP_SECRET_B` / `LAB_CA_PATH` |
| `sensor.export` | `true` (inventory exports only `sensor-b`; the remote input is `export: false`) |

## 4. Tests run and results

| Test | Environment | Result |
|---|---|---|
| `python -m unittest discover -s tests`: unit tests with in-memory fakes (`tests/unit`), including sensor silence, boot restart, peer outage without replay, revoked export, stale and lost-ACK sessions, an A-style config, and 16 JSON contract fixtures (`tests/fixtures/contract`) | native B, **isolated/mock** | pass |
| `tests/same_host/test_adapters_loopback.py`: real Paho and Autobahn against loopback stubs (reconnect, denial, TLS trust and hostname, WAMP-CRA, rejoin) | B loopback, **same-host** | pass |
| `tests/same_host/test_mosquitto.py`: real Mosquitto 2.1.4 started by the test: local ACL matrix and delivery, anonymous refused, TLS **stand-in for Broker A** with the `peer-b` ingress ACL (allowed ingress write; stable input, light commands and other sources denied), real agent and request processes with a **stub** coordinator | B loopback, **same-host** | pass |
| `tests/same_host/test_outages.py`: real Mosquitto restarts (peer stand-in and local broker): bounded reconnect, resubscription, no stale replay, lease renewal after outage | B loopback, **same-host** | pass |

All 54 tests pass with the project `.venv` (about 2 min). With another Python the same-host tests skip (skipped, not failed), not fail. Run: `.venv\Scripts\python.exe -m unittest discover -s tests`.

- Found and fixed: a failed first WAMP join raised a bare timeout and kept retrying; it now raises `FederationError` and stops.
- Mosquitto grants a SUBACK it will not serve. Unauthorized readers get no messages, so test read access by delivery, not SUBACK.
- MQTT certificate errors surface only as a connect timeout.

Run guide: [run-windows-b.md](run-windows-b.md). `scripts/b_local_broker.py` sets up, starts and stops B's real local broker on 127.0.0.1:1883 (Git-ignored `.local/` for generated credentials). Live check on 2026-12-17 (B only, no peer, no router): the real agent connected to it and ran locally while the WAMP router was unreachable, and the request command round-tripped through the broker and ACLs, returning `sdio.error.unavailable` as expected with no coordinator session. Broker stopped afterwards; `.local/` still holds the generated credentials. Reconnect delay is now bounded to 1–8 s (Paho's default grows to 120 s).

## 5. Blockers and decisions before real LAN or integrated tests

1. A's `common/` must be on B; reconcile models, topics, clock and config.
2. Broker A on 8883 with TLS and the `peer-b` login (port closed today); both CA certificates; the name or address and SAN B must dial.
3. Ubuntu WSS host, port, path and realm; confirm WAMP-CRA.
4. Clocks: A is about 2–3 s behind B and `w32time` is stopped on B, so freshness checks (5 s) are unreliable until fixed.
5. Dependencies (paho-mqtt 2.2.0, autobahn 26.11.2, pyyaml 6.0.5) are in B's `.venv` but not in `pyproject.toml`; A owns packaging.
6. The Mosquitto service on B is Running/Automatic on default config; stopping it needs an elevated shell.
7. Paho may retransmit an in-flight QoS 1 message after reconnect, so destination age and duplicate checks must cover it.
8. `SourceForwarder` limits one forward per 0.2 s per route (assumed value).

## Contract questions

For Windows A:
1. Should `DestinationPort` be `install_destination(assignment, *, deadline, session_id) -> bool`, `revoke`, `route_health`? How does it map to the existing `DestinationMapper`?
2. Actual names and fields in `common/models.py`, `topics.py`, `clock.py`, `config.py`?
3. Is a publisher/client readiness contract needed beyond `connect` = CONNACK, `subscribe` = SUBACK, `publish` -> bool?
4. Local snapshot response shape. B assumes `{request_id, observation}` or `{request_id, error}`. The request has no `resource_id`; B picks the first authorized resource.

For Ubuntu:
5. Session lifecycle: B keeps routes until lease expiry when WAMP drops, and drops all routes and pending ACKs on a new registration. Correct?
6. Poll reply `{session_id, assignments[]}` with the section 8.2 fields: confirmed? Is `lease_seconds: 0` possible?
7. ACKs: B sends only `result: "ok"`; a failed install sends nothing and retries. Is a failure ACK wanted? Which error URI for an unknown route?
8. B refuses to reinstall a removed route unless the revision increases (reset on new registration). Does the coordinator always issue a new revision?
9. Procedure URIs (`sdio.domain.b.*`, `sdio.agent.b.read_local`), allowed/denied roles, and the `read_local` arguments/reply?
10. WSS host, port, path, realm, certificate SAN; is WAMP-CRA the chosen authentication?

For the peer link (A):
11. `peer-b` username, ACL prefix, credential delivery, CA certificate, and the hostname/SAN B must dial.

## Endpoints still needed

Broker A on 8883 (TLS; currently closed), Ubuntu WSS address, both CA certificates, and synced clocks (A about 2–3 s behind B).
