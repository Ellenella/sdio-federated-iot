# Windows B milestones

Owner: Windows B (Claude Code). Source: [implementation-windows-b.md](implementation-windows-b.md) and the [sdio-windows-b skill](../.claude/skills/sdio-windows-b/SKILL.md). Rules: [AGENTS.md](../AGENTS.md).

Status values: `not started` · `in progress` · `blocked` · `done`. Evidence class for every check: **mock**, **same-host** or **multi-host**. A milestone is `done` only when every exit check has evidence of the required class.

## Overview

| # | Milestone | Depends on | Exit evidence | Status | Target date |
|---|---|---|---|---|---|
| M0 | Prove the real LAN | Windows A broker listener, Ubuntu WSS exposure | multi-host | in progress — B->A TCP pass; 8883, WSS, clock open ([results](m0-windows-b-preflight.md)) | |
| M1 | Contracts and transport adapters | Reviewed shared-contract checkpoint (A + Ubuntu) | mock + same-host | in progress — adapters done with mock and same-host evidence; reviewed contract checkpoint open | |
| M2 | Direct source forwarding B -> A | M0, M1, A destination mapper | multi-host | in progress — forwarder done (mock + same-host, TLS stand-in for A); multi-host open | |
| M3 | Shared DomainAgent and snapshot | M1, Ubuntu coordinator RPCs | same-host + multi-host | in progress — agent and snapshot done (mock + same-host, stub coordinator); Ubuntu RPCs open | |
| M4 | Declarative IOFlow integration (E2, E3) | M2, M3, Ubuntu reconciler | multi-host | not started | |
| M5 | Fault tests (E4a/E4b) and handoff | M4 | multi-host | not started | |

Current repository state (2026-12-17): B modules, config, Mosquitto templates and tests exist in `src/sdio_federated_iot/domain/`, `configs/` and `tests/` (see [handoff](handoff-windows-b.md)). Evidence so far is **mock** (`tests/unit`) and **same-host** (`tests/same_host`, loopback stubs and real Mosquitto 2.1.4); no multi-host evidence yet. The older untracked `src/domain_b/` (`wind_sensor`, `broker2`) holds only empty files; the plan forbids a separate B simulator, so decide with Windows A whether to retire it. Do not delete it unasked.

---

## M0 — Prove the real LAN

Goal: know, with evidence, that B can reach A's broker and Ubuntu's WAMP router over the hotspot. Skill: `sdio-network-preflight`.

Tasks
- [x] Record hotspot provider, B address/subnet, Windows version, Python and Mosquitto versions, power/sleep behavior (Mosquitto 2.1.4 installed 2026-12-17; see [results](m0-windows-b-preflight.md)).
- [ ] B -> A: TCP to a temporary listener on A, then MQTT/TLS on A:8883 with the scoped `peer-b` identity.
- [ ] Verify the peer ACL: allowed write to B's ingress topic; denied writes to A's stable input and light commands.
- [ ] B -> Ubuntu: authenticated WSS through the selected WSL exposure on A (not A's localhost).
- [ ] Record hostname resolution or trusted IPs, certificate SANs, and clock skew between A and B.

Exit criteria
- All checks above pass from B (multi-host), with TLS validation on. No peer listener on B.
- If client isolation blocks the path: status `blocked`, reported to A/Ubuntu owners. No relay added.

## M1 — Contracts and transport adapters

Goal: tested MQTT and WAMP adapters that the shared agent can build on. Skills: `sdio-contract-review`, `sdio-windows-b`.

Tasks
- [x] Contribute transport requirements and JSON fixtures (`tests/fixtures/contract/`, 16 files, checked against the code by a test); [ ] wait for the reviewed checkpoint.
- [x] `mqtt_client.py`: Paho 2.x callback API v2, MQTT 5, separate local and peer clients, QoS 1, non-retained, bounded short-expiry queues.
- [x] Ready only after CONNACK/SUBACK; defined timeout/error behavior; subscription ownership reference-counted per topic.
- [x] Paho threads only enqueue immutable events onto a bounded asyncio queue; futures complete on the owning loop.
- [x] `wamp_client.py`: Autobahn asyncio, authenticated WSS, exact allowed procedure URIs, finite RPC timeouts, reconnect with bounded backoff.
- [x] Unit/component tests runnable on Windows and Linux CI.

Exit criteria
- [x] Reconnect delay is bounded (1–8 s); real-Mosquitto outage tests show reconnect, resubscription and no stale replay (same-host).
- [x] Adapter tests pass independently of the full federation system (mock + same-host broker).
- [x] Timer/expiry code is never blocked by network waits (mock: a route expires while a poll is stuck, `tests/unit/test_expiry_independent.py`).
- [ ] Reviewed shared-contract checkpoint; A's `common/` replaces the provisional models.

## M2 — Direct source forwarding B -> A

Goal: B forwards approved local observations straight to Broker A, and stops when it must.

Tasks
- [x] `forwarder.py`: install source routes only from validated assignments; peer endpoint and credentials from trusted config.
- [x] Separate local Broker B subscription and authenticated peer Broker A publisher.
- [x] Validate local observation and local export before every forward; keep source identity, boot, sequence and timestamp in the RouteEnvelope.
- [x] Stop on export denial, authoritative removal or local expiry; drop stale pending work; close unused peer clients and subscriptions.
- [x] Recheck session/revision/expiry after each awaited connect/subscribe; drop stale late completions instead of ACKing them.
- [x] Test with isolated short-lived harness grants only.

Exit criteria
- [ ] Permitted observation delivered B -> A over TLS and accepted by A's mapper (multi-host). Same-host only so far: delivered over TLS to a stand-in Mosquitto, not to A.
- [ ] Unauthorized topics denied (same-host on the stand-in: yes; on A: open); forwarding stops after authoritative removal (same-host: yes) and within the lease on expiry (mock: yes).

## M3 — Shared DomainAgent and snapshot

Goal: one configuration-driven agent that runs as source on B and destination on A.

Tasks
- [x] `agent.py`: register approved inventory; replace sessions correctly; one poll in flight; ignore obsolete responses after reconnect.
- [x] Successful full polls are authoritative; timeout/error is not an empty assignment set.
- [x] Expiry from poll-request start + `lease_seconds`, running independently of WAMP. Same-revision renewal does not resubscribe.
- [x] ACK exact UID/revision/role/session after effective install/removal; retry idempotently; retain removed-route identity for removal ACK retries.
- [x] Health reports heartbeat, sensor freshness and peer connection separately (ages/counters, no sensor payloads over WAMP).
- [x] `request.py`: fresh local cache for authorized `read_local`; bounded, correlated, deduplicated local MQTT snapshot request/reply.

Exit criteria
- [ ] Same agent code runs with `domain-a` and `domain-b` configs (no subclass, no fork). The class builds and refuses export from an A-style config (mock); a running A agent and the destination role (A's mapper) are open.
- [x] Fake-clock tests for expiry, stale session/revision, lost ACK and late poll pass (mock).
- [ ] E2: one correlated snapshot returned, no stream created, no controller input changed. Same-host with a stub coordinator: snapshot returned, no route created; real coordinator and controller check open.

## M4 — Declarative IOFlow integration (E2, E3)

Goal: Kubernetes IOFlow changes drive the route end to end without restarting controllers.

Tasks
- [ ] Integrate with the coordinator's destination-before-source lifecycle: A install ACK before B grant.
- [ ] Enable, disable, re-enable and delete one IOFlow; record route UID/revision/session per step.
- [ ] Verify Controller A PID/config unchanged throughout.
- [ ] Integrated profile (if in scope): wrong mapping gives no stream; correct mapping traces UID -> board -> flow -> ACKs -> accepted sample.

Exit criteria
- E3 passes multi-host with route-correlated, sanitized evidence. E1 still passes with domain-b config and Ubuntu stopped.

## M5 — Fault tests (E4a/E4b) and handoff

Goal: bounded fallback and recovery under faults, then a clean handoff. Skills: `sdio-integration-validation`, `sdio-handoff`.

Tasks (each fault action approved before running)
- [ ] Sensor B silence with agent alive; boot restart; duplicate/reordered observations. Mock done (`tests/unit/test_faults.py`); repeat multi-host.
- [ ] Peer disconnect; bounded reconnect queue with no stale backlog replay. Same-host on a stand-in done (`tests/same_host/test_outages.py`); repeat multi-host.
- [ ] Late poll, lost ACK, wrong session, revoked export. Mock done; repeat multi-host.
- [ ] E4b management outage: stop Ubuntu services/WSL on A only (not Windows A). Stream continues only within grants, then expires; local B keeps running.
- [ ] Recovery requires current authorization and a new revision where the old route was invalidated.

Exit criteria and handoff
- E4a/E4b show bounded fallback and recovery (multi-host; latency only after clock-skew check).
- Handoff contains commit ID, changed modules/interfaces, tests with environment and evidence class, actual versions, sanitized logs and open blockers.

## Out of scope

Dashboard, central relay, reverse flow A -> B, dynamic ACL subsystem, high availability.
