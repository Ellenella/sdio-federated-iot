# Milestone status and next plan — 2026-12-17

Working plan, not evidence. **Updated later on 2026-12-17** with the Ubuntu handoff, A's Gate 0 read-only report (`docs/handoffs/2026-12-17-windows-a-gate0-report.md`) and A's Gate 1 contract work (`docs/contract-review-2026-12-17.md`). Built from: AGENTS.md, the specification (§13 milestones, §12 integration gate, §15 open decisions), the three machine plans, the Windows B handoff of 2026-12-17, and an inspection of this checkout (Windows A content). The Ubuntu handoff arrived (provisional-ubuntu-v1, 91 isolated tests, nothing executed against Crossbar/K3s/provider). Its checkout in WSL is separate and lacks `AGENTS.md` and the spec/design docs.

## 1. Research goal and contribution (what everything below serves)

Question (design §1.1): can one authorized Kubernetes `IOFlow` configure and retire a cross-domain input linked to a **verified Stack4Things board** while both intersections keep local control?

The project's own extension, beyond reusing the 2025 Kubernetes/Stack4Things provider and the Super Broker sequence, is to **join a verified infrastructure identity to SDI/O eligibility**: integrated admission (§12), measured by R09 (provider and virtual-board identity) and R10a–d (identity-gated grant, cutoff, recovery, management outage). Traffic is only the visible workload. The core result is E1–E4 / R01–R08. The contribution is R09/R10. Both are needed for a complete result. The docs say not to leave the provider investigation until week 4.

## 2. Where we are

Evidence levels: **U** = unit/in-memory, **L** = single-host loopback with real broker/router or stubs, **N** = real two-PC LAN, **I** = integrated provider. Only N and I count toward E1–E4 and R01–R10.

| Milestone (spec §13) | Windows A (this checkout) | Windows B (handoff) | Ubuntu | Exit condition met? |
|---|---|---|---|---|
| M0 environment | Checked 2026-12-17: Wi-Fi now `10.174.114.82/24` on hotspot "ella's A16 2" (Windows profile **Public**, gateway `10.174.114.98`), so the earlier `10.99.201.x` addresses are stale; WSL `networkingMode=mirrored`; **Mosquitto not installed**; W32Time stopped (manual); no listeners on 1883/1884/8443/8883. `.venv` is Python **3.14.4**, `.python-version` is 3.12. Earlier evidence: B reached a WSL listener on A at `10.99.201.82:8080` (old subnet) | Python 3.12.16, Mosquitto 2.1.4 installed; w32time stopped; clock ~2–3 s ahead of A | Ubuntu 22.04.5, WSL 3.0.5 mirrored; K3s present; Crossbar **not installed**; WSL mosquitto on 127.0.0.1:1883 (blocks native A on 1883 via shared loopback). A check: Hyper-V default inbound already Block, only stale port rule is `WSL HTTP 8080` (old subnet) | **No**: no B→A TLS, no WSS, clocks not synchronized |
| M1 independent domains | models, topics, clock, config, sensor, light, controller: 259 tests pass (U) | MQTT/WAMP adapters (L: real Paho, Autobahn, Mosquitto ACLs) | n/a | **No**: E1 not run; no MQTT entry points for sensor/light/controller yet |
| M2 direct data spike | `DestinationMapper` complete (U, in-memory pipeline) | `SourceForwarder` over TLS to a stub peer (L) | *pending* | **No**: no observation over the real peer route |
| M3 federation control | n/a (B owns the agent) | Agent register/poll/ack/snapshot + `request` CLI against a stub coordinator (L) | coordinator, route allocator, SQLite v2, snapshots, WAMP authz (U, 91 isolated tests); **wire format diverges from spec §8** (contract review U1–U9) | **No**: E2 not run |
| M4 declarative flow | — | — | *pending* | No |
| M5 resilience | — | — | *pending* | No |
| M6 integrated evaluation / R09–R10 | — | — | board verifier logic (U); S4T adapter unwired; **no provider on the cluster** | No |

Summary: **the code is at roughly M3 on the edge side, but every exit condition from M0 on is still open.** No code is shared yet: the repository has no commits, and B's modules exist only on PC B. The bottleneck is no longer code. It is (1) the shared contract commit and (2) the real LAN.

### Gate 1 progress on A (2026-12-17, evidence U)

Done on A, uncommitted: C1 (`route_health()`), C3 (B's keys accepted as optional/provisional, `configs/domain-b.example.yaml`), C5 (paho/autobahn pins declared, not installed), C6 (control-plane models + 15 valid / 22 malformed fixtures), plus a fix for nested `schema_` serialization. First commit `e1b4c6e` on `feat/shared-contracts`. A's `.venv` rebuilt on CPython 3.12.13 with B's paho/autobahn pins: 326 tests pass (3.14 env kept as `.venv-py314.bak`).

M1 prep on A (evidence U + single-process dry run, **not E1**): sensor/controller/light services on a bus port, `domain.local_app --bus memory` runner, JSON-lines logs (§14.3), `evaluation.phase_check` for "no invalid phase transitions", controller local-sensor timeout fix, Broker A ACLs + unverified conf template (`configs/mosquitto/`), read-only `scripts/windows/gate0-preflight.ps1`. 367 tests on 3.12. Real-clock dry runs, 90 s each, A and B configs: 90 samples, 10–11 legal transitions, no errors. Remaining for E1: B's MQTT adapter in the tree, Mosquitto on A (approval) and the 1883 decision, then 10 min per PC with management stopped.

Built on A assuming the prerequisites (B's adapter, Mosquitto, CA, hosts) — **code and U tests only, nothing run against them**: `domain/destination.py` (ACK after SUBACK, recheck after await, renewal without resubscribe, authoritative removal, local sweeper; 16 tests incl. revoke/session-change races), per-process entry points `python -m ...domain.{sensor,light,traffic_controller}` with role credentials (`common/secrets.py`) and one adapter seam, `evaluation/broker_smoke.py` (ACL by delivery: local matrix, observe, peer; Paho mechanics checked once against WSL's loopback broker), `evaluation/wamp_smoke.py` (WSS join + denied calls/registrations), `docs/setup-windows.md` runbook. 405 tests on 3.12.

Observed 2026-12-17 ~18:15 UTC (read-only): Ubuntu now runs Crossbar on `10.174.114.82:8443` and `127.0.0.1:8443` plus its coordinator and reconciler, so its handoff's "not run" list is out of date. Open: C2, C7 (B), the C6 error shape (Ubuntu), Ubuntu's wire alignment U1–U9 and the proposed `offer_seq` amendment A1. Details: `docs/contract-review-2026-12-17.md`.

## 3. Contract reconciliation: B's handoff against A's actual code

These conflicts were found by reading A's code. They must be resolved before B's files can join the shared tree. Use `/sdio-contract-review`.

| # | Topic | Windows B assumed | Windows A actually has | Proposed resolution (needs owner agreement) |
|---|---|---|---|---|
| C1 | Destination port | `install_destination(assignment, *, deadline, session_id) -> bool`, `revoke`, `route_health()` | `install_destination(assignment, *, session_id: UUID, poll_started_monotonic: float) -> InstallResult` (outcomes INSTALLED, RENEWED, STALE_SESSION, STALE_REVISION, SLOT_CONFLICT, LEASE_EXPIRED, INVALID_*); `begin_session(session_id)`; `revoke(uid, revision) -> bool`; `sweep()`; `accept(topic, payload)`; **no `route_health()`** | Keep A's signature: it follows the spec (deadline = poll start + lease). B's agent passes the poll-start monotonic time and maps `InstallResult.accepted` to the ACK. A adds `route_health()` returning `accepted_count` and `last_valid_sample_age_ms` (§8.2). |
| C2 | Publisher port | publish returns `bool` (readiness) | `DestinationPublisher.publish(topic, payload, *, qos, retain) -> None` | Agree on one return (bool or raise), plus CONNACK/SUBACK readiness semantics as Gate 1 requires. |
| C3 | Config schema | `peers.<domain>.{host,port,identity,credential_ref,ca_ref}`, separate `agent_credential_ref` / `requester_credential_ref`, `wamp.ca_ref` | flat `mqtt.{local_credential_ref, peer_advertised_host, peer_port, peer_ca_ref}`, no `wamp.ca_ref`; strict `extra="forbid"` | `domain-b.example.yaml` **will fail** A's loader. Extend A's `DomainConfig` with B's keys (they are needed: separate local roles, peer identity, WAMP CA) in one reviewed change. |
| C4 | Models/topics/clock | provisional copies in `forwarder.py` | `common/models.py` (Observation, Endpoint, flat Assignment with canonical-topic validation, RouteEnvelope, Ack, Role, Operation, AckResult), `common/topics.py` (local_observation, peer_ingress, local_input, input_status, light_*, snapshot_request/response), `common/clock.py` (Clock, SystemClock, FakeClock), `common/errors.py` | Delete B's provisional copies and import from `common/`. Adjust `runtime.py` wiring. |
| C5 | Packaging | paho-mqtt 2.2.0, autobahn 26.11.2, pyyaml 6.0.5 in B's venv only | pyproject declares only pydantic and PyYAML; requires `>=3.12` | A adds paho-mqtt and autobahn (pinned to B's tested versions) and pytest. Rebuild A's venv on **3.12** so both PCs match. |
| C6 | Snapshot response | `{request_id, observation}` or `{request_id, error}`; B picks the first authorized resource | topic builders exist; no response model | Add a shared response model plus fixtures. Ubuntu confirms the error shape. |
| C7 | Session change | new registration drops all routes and pending ACKs | `begin_session` makes the active grant dormant and keeps dedup until the old deadline | Agree one behavior; the A README already lists this as open. |
| C8 | Test runner | `unittest` | `pytest` | pytest runs unittest suites; no change needed. |

## 4. Next milestones, in order

### Step 1: Gate 1, the shared repository and contract commit (now; A + B, Ubuntu reviews)
1. On A: review the untracked tree, then make the first reviewed commit (`chore/bootstrap` + `feat/shared-contracts`). Needs user authorization.
2. Resolve C1–C7 above. Add shared JSON fixtures for registration, poll, ACK, snapshot and error cases, including malformed ones.
3. Bring B's modules and tests in on `feat/edge-transports`, importing from `common/`. `runtime.py` loads config through `common.config`.
4. Fix packaging (C5). Recreate A's venv on Python 3.12.
5. **Exit:** one commit ID; A's 259 tests and B's 31 tests pass on **both** PCs from the same revision. Plain Windows CI optional.

### Step 2: Gate 0 / M0, the real network (in parallel with Step 1; needs both PCs and WSL)
Use `/sdio-network-preflight`.
1. Both PCs on the hotspot; record addresses and subnet; check client isolation with a temporary TCP listener B→A.
2. Broker A: TLS listener on 8883, lab CA, a certificate whose SAN matches what B dials, `peer-b` identity, ACL limited to `domains/intersection-a/federation/ingress/intersection-b/#`. Scope the firewall rule to B's address. Ask before any firewall change.
3. Verify from B: the allowed ingress write succeeds; writes to A's stable input and light command are denied, checked **by delivery, not SUBACK** (B's finding).
4. WSL exposure (mirrored or NAT): A **and** B reach Ubuntu WSS; WAMP-CRA positive and negative tests.
5. Clocks: start and sync w32time on B (elevated); measure A/B/WSL skew. Required before any freshness or latency claim (5 s bound).
6. **Exit:** spec M0 is met (both transports pass, with recorded evidence).

Corrections to the Gate 0 network plan from the earlier session (checked against the spec and A's state):
- The phone hotspot renumbered its subnet (`10.99.201.x` became `10.174.114.x`). Rediscover both addresses at the start of every session. For TLS, use a DNS name in the certificate SAN (e.g. `intersection-a.lab`, mapped in B's hosts file) rather than only an IP, so a new hotspot subnet needs a hosts-file edit, not a new certificate. Update `peers.intersection-a.host` in B's config to match.
- U1: in mirrored mode WSL should show **A's** address (`10.174.114.82`). B's address appearing in WSL was never the right thing to check.
- The successful WSL :8080 test went through the Hyper-V firewall that WSL uses, not Windows Defender Firewall, which protects native processes. It proves the hotspot does not isolate clients (on the old subnet). It does not prove native A is reachable, so the 1884 test is still needed. The Wi-Fi profile is Public, so expect Defender to block 1884 until a rule scoped to B's current address exists.
- B3: also check that `peer-b` can **read nothing** (verify by delivery, not SUBACK), that anonymous and wrong-password connections fail, and that a write to another source prefix (e.g. `.../ingress/intersection-c/...`) is denied.
- Missing from that plan: install Mosquitto on A (needs approval); start and sync W32Time on **both** PCs (stopped on both); the Gate 1 contract commit.

### Step 3: M1 exit, E1 local independence (A + B)
1. A adds MQTT entry points for `domain.sensor`, `domain.light` and `domain.traffic_controller`, using B's `mqtt_client`. `python -m ... --config` per §5.
2. Local Mosquitto ACLs on A (B already has `broker-b.acl`). The same code runs on B with `domain-b.yaml`. This gives B its simulator; B needs no simulator of its own.
3. **Exit:** both loops run for 10 minutes with Ubuntu stopped and no invalid phase transitions. Evidence level N.

### Step 4: M2 exit, real direct route (A + B)
1. An isolated harness grant (labelled, short-lived, no production bypass): Sensor B → Broker B → Agent B → TLS → Broker A → `DestinationMapper` → stable input → Controller A.
2. **Exit:** one observation follows the real peer route (log or packet correlation), and the forbidden stable-input write fails. Controller A shows `LOCAL_PLUS_REMOTE` (17 s for counts 10/25).

### Step 5: M3, federation control (all three; depends on the Ubuntu handoff)
1. The real coordinator replaces B's stub: register/poll/ack/discover/snapshot, with the destination ACK before the source grant.
2. **Exit:** E2 (authorized snapshot; denied request leaks no metadata), plus an API-driven route without a hard-coded peer.

### Parallel track: R09 provider verification (Ubuntu; start now)
Use `/sdio-provider-verification`. Pin the provider and image, provision one disposable virtual board, check its identity on both sides, restart and verify there are no duplicates, then clean up. Report early if a custom provider would be required; that changes the scope.

### Later
- M4 / E3: IOFlow by `kubectl`, enable/disable/delete, Controller A PID unchanged.
- M5 / E4a–E4b: stop only Sensor B; stop only WSL/management. Bounded fallback and recovery with a fresh revision.
- M6: R10a–d against the same board and source; correlated evidence via `/sdio-integration-validation`.

## 5. When the Ubuntu handoff arrives, check
- Status of its M1–M3 items, Gate 0 WSL exposure, and the provider investigation.
- Answers to B's questions 5–10: session lifecycle on WAMP drop or new registration; the poll reply shape and whether `lease_seconds: 0` can occur; failure ACKs and the error URI for an unknown route; whether revisions always increase after removal; exact procedure URIs, roles and `read_local` arguments; WSS host, port, path, SAN and authentication method.
- Whether its fixtures match A's `common/models.py` (flat Assignment, canonical topics, `schema` alias).
- Then update §2 and §4 of this file.

## 6. Decisions still open with the professor (spec §15)
1. Hybrid local MQTT / central WAMP.
2. Whether direct peer forwarding on a fixed LAN satisfies the SDI/O topology requirement.
3. Virtual board placement, and whether an observe-only provider milestone is accepted.
4. Whether a one-shot snapshot via central WAMP is acceptable.

## 7. Risks
- Integration is behind code: four milestones of code, zero N-level evidence. Prioritize Steps 1–2 over new features.
- Clock skew (2–3 s against a 5 s bound) invalidates E3/E4 freshness results until fixed.
- Python version drift (3.14 on A, 3.12 on B).
- The provider gate is still unknown and is the critical path for the contribution (R09/R10).
- Paho QoS 1 may retransmit after reconnect; the destination's duplicate checks must cover it (A's dedup by boot/sequence should; add a test).
