# Windows B implementation plan — Claude Code

## Fixed context

Three logical environments on TWO physical PCs:
- Windows A / Intersection A: OpenCode; destination and shared/local simulation ownership.
- Windows B / Intersection B: this Claude Code workstream; source and shared edge transport/agent ownership.
- Ubuntu manager: another Claude Code session, WSL2 ON WINDOWS A, not a separate physical PC.

Use the private hotspot LAN. Test peer reachability; do not assume hotspot clients can communicate. Ubuntu coordinates over WAMP; continuous B -> A data goes directly over MQTT/TLS. No third project MQTT broker on Ubuntu. Read docs/implementation-specification.md, docs/detailed-software-design.md and diagrams 01–06 before coding.

## Owned files and boundaries

- src/sdio_federated_iot/domain/{mqtt_client,wamp_client,agent,forwarder,request}.py
- configs/domain-b.example.yaml and B broker templates
- Unit/component tests for those modules and B-side integration/fault scripts
- B setup documentation, coordinated with Windows A owner of shared Windows setup

Windows A owns common/, packaging, sensor/light/controller and input_mapper.py. Ubuntu owns federation/, sdio/, Kubernetes, SQLite and external integration. Both Windows PCs use the SAME domain package and agent, configured by identity/role. Do not build a second simulator or AgentB subclass. Agree MQTT/WAMP port interfaces before dependent work.

## M0 — prove the actual LAN

1. Record hotspot provider, B address/subnet, Windows version, installed Python/Mosquitto and power/network behavior.
2. From B, test A's temporary TCP listener, then A:8883 MQTT/TLS with a scoped peer-b identity. Verify allowed ingress write and denied stable-input/light-command writes. Do not expose a peer listener on B for the one-way MVP.
3. From B, test Ubuntu WSS through the selected WSL exposure path on Windows A. Windows A localhost tests do not establish B reachability. Cooperate with A/Ubuntu owners on firewall, routing and certificate identity.
4. Record hostname resolution or trusted configured IPs and certificate SANs. Do not disable TLS validation. If peer isolation blocks the data path, report the blocker rather than adding a relay.

## M1 — contract and adapter implementation

Wait for the reviewed shared-contract checkpoint; contribute transport requirements and common JSON fixtures. Keep existing untracked work intact.

- Paho MQTT 2.x callback API v2, MQTT 5, role-specific identities, distinct local/peer connections, QoS 1, non-retained data and bounded short-expiry queues.
- Connect/subscription installed only after successful CONNACK/SUBACK. Specify timeout/error behavior and subscription ownership/refcount where handlers share a topic.
- Paho threads enqueue immutable events onto a bounded asyncio-owned queue; no callback-thread mutation of routes. Futures complete on the owning event loop.
- Autobahn asyncio, authenticated WSS, exact allowed procedure URIs, finite RPC timeouts and reconnect/backoff. Do not implement raw WAMP JSON over WebSocket.
- Test adapters independently before the full federation system; isolate blocking work from expiry timers.

## M2 — direct source forwarding

- Validate local observations and local export before every forward.
- Install source routes only from validated assignments; resolve peer endpoints/credentials from trusted config.
- Use separate local Broker B subscription and authenticated peer Broker A publisher.
- Preserve source identity, boot, sequence and timestamp in RouteEnvelope.
- Test route installation with isolated short-lived harness grants; no production hardcoded permanent grant.
- Stop publication on local export denial, authoritative removal or local expiry; discard pending stale work, close unused peer clients, and release unused subscriptions.
- Recheck session/revision/expiry after awaited connect/subscribe; remove stale late completions instead of ACKing them installed.

## M3 — shared DomainAgent and snapshot

- One configuration-driven agent composes source/destination roles; it must work on A as well as B.
- Register approved inventory; replace agent session correctly; one poll in flight; ignore obsolete responses across reconnect.
- Full successful polls are authoritative; timeout/error is NOT an empty assignment set.
- Compute expiry from poll-request start + lease_seconds; renewal needs that timing context. Expiry runs independently of WAMP connectivity.
- ACK exact UID/revision/role/session after effective install/removal; retry idempotently. Retain removed-route identity long enough to retry removal ACKs.
- Distinguish domain heartbeat, sensor freshness and peer connection health. Report ages/counters, not continuous sensor payloads through WAMP.
- Cache valid local sensor data for authorized read_local RPC. Implement bounded correlated local MQTT snapshot requester/response, deduplication and ACLs; no implicit stream or stable-input update.

## M4/M5 — declarative integration and faults

- Integrate actual coordinator destination-before-source lifecycle and Kubernetes IOFlow changes.
- Same-revision renewal does not resubscribe/reconnect unnecessarily. Expired/revoked route recovery requires current authorization/new revision as specified.
- Test sensor silence while agent remains alive; boot restart; duplicate/reordered observations; peer disconnect; late poll; lost ACK; wrong session; revoked export; bounded reconnect queues.
- On management outage, direct stream can continue only within grants; independent expiry stops it. Local B simulation always continues.
- Management outage isolation: stop Ubuntu services/WSL on A, not Windows A itself. Full A shutdown also removes the destination broker and is a different compound fault.

## Approved strengthening

- Follow shared AGENTS.md plus CLAUDE.md reference once created; read both explicitly and preserve topology/ownership constraints.
- Contribute Windows/Linux CI-safe contract and unit tests; do not label mocks as real LAN tests.
- Use tested platform dependency locks supplied by shared packaging owner; report compatibility changes before editing shared metadata.
- Keep credentials, private keys, local configs and raw private logs out of Git; use sanitized fixtures/examples.
- Add B PowerShell preflight/start/stop scripts with precise process targeting and no passwords on command lines.
- Participate in SQLite hardening contract review, but Ubuntu owns migrations.

## Exit evidence and handoff

Run the common local simulation with domain-b configuration; E1 remains functional without Ubuntu. Prove permitted direct peer delivery and denied unauthorized topics. E2 returns one correlated snapshot without stream. E3 enables/revokes without controller restart. E4a/E4b produce bounded fallback and recovery with fresh authorization.

Return commit ID, changed modules/interfaces, tests run and their environment, actual versions, sanitized logs, and unresolved blockers. Measure cross-host latency only after clock-skew verification. Use one reviewed contract revision across all sessions; do not silently change schemas, topics or lease semantics. No additional device-management dashboard, central relay, reverse flow, dynamic ACL subsystem or HA scope is authorized.

## Integrated run · two PCs, three environments

Follow [§12 of the implementation specification](implementation-specification.md#12-stack4things-and-crossplane-integration-gate) and [the design rationale](detailed-software-design.md). Windows A and B join the same private external hotspot or router. Ubuntu WSL2 shares PC A. Verify isolation, reachability and clocks first. The integrated run connects one verified board to intersection-b/sensor-b. An isolated synthetic run is useful for debugging and must be labelled separately.

| Checkpoint | Responsibility and evidence |
|---|---|
| Baseline | Keep a 25-vehicle local source active. Prove the local loop works without management. An incorrect board mapping must produce no authorized stream. |
| Identity | Register intersection-b/sensor-b on the authenticated session. Ubuntu associates the lab board. Never claim that Lightning-Rod runs on B without actual evidence. Never let a sensor payload verify its own identity. |
| Activation | Wait for the source assignment after A ACK. Record flow UID, revision, session reference, boot ID and sequence on the first direct MQTT/TLS publication to Broker A. Use separate local and peer clients. |
| Negative | Keep local sampling during mapping withdrawal. Stop forwarding on revoke or deadline, whichever comes first. Capture the final forwarded sequence and a later local-only sample. Test sensor silence and WAMP loss independently. |
| Recovery | Discard obsolete session responses, require a valid grant and ensure exactly one forward per fresh sequence. Revoke the flow and confirm that the local simulator still runs. |

Send no continuous samples through Ubuntu. Share sanitized timing and correlation records with the destination and management workstreams. Keep secrets and raw credentials out of exports.
