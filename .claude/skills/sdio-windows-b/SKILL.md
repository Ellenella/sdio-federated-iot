---
name: sdio-windows-b
description: Implement and validate Windows B MQTT/WAMP adapters, the shared configuration-driven domain agent, source forwarding and snapshot requester for the Claude Code workstream.
---

# Windows B / source and shared agent workstream

## Read first

Read [shared rules](../../../AGENTS.md), the [B plan](../../../docs/implementation-windows-b.md), [specification](../../../docs/implementation-specification.md) §§5–9, 11–14, and the [edge design](../../../docs/detailed-software-design.md). A supplemental B handoff (`docs/implementation-windows-b_claude.md`, not yet in the repository) is reference material when present; flag material conflicts with the specification rather than silently choosing one.

## Ownership and workflow

0. Before any federation work, prove the actual LAN with `sdio-network-preflight` (B -> A TCP, then MQTT/TLS on A:8883 with the scoped peer-b identity; B -> Ubuntu WSS through the selected WSL exposure on A). Do not expose a peer listener on B. If hotspot isolation blocks the data path, report the blocker; never add a relay.
1. Confirm Windows B and inspect current files. Own `domain/{mqtt_client,wamp_client,agent,forwarder,request}.py` and B config/tests. A owns common models, simulator and destination mapper; Ubuntu owns route allocation and board verification. Both Windows domains run this SAME agent with role-specific configuration.
2. Agree port/adapter/model fixtures before dependent work. Paho 2.x callback API v2 with MQTT 5 uses role-scoped local and peer clients, successful CONNACK/SUBACK readiness, bounded queues and short-lived non-retained observations. Network callbacks enqueue immutable events onto one asyncio state owner; never mutate grants from callback threads or block expiry on network waits. Specify connect/subscribe timeout and error behavior, and reference-count subscription ownership where several handlers share a topic. Test adapters independently before the full federation system.
3. Use Autobahn asyncio for authenticated WSS and exact permitted RPCs, finite timeouts and bounded backoff. Register approved inventory; replace sessions correctly; serialize polls, discard old in-flight responses on reconnect and distinguish authoritative successful snapshots from timeout/error.
4. Apply full assignments idempotently. Compute local expiry from that poll's request-start monotonic time. No ACK/data-message deadline renewal, permanent cache grant, or ACK before effective installation. Retain removed-route UID/revision/role/session for idempotent removal ACK retries. Recheck session/revision/expiry after each awaited connect/subscribe; remove stale late completions instead of ACKing them installed. Same-revision renewal extends the deadline without resubscribing or reconnecting. Install source routes only from validated assignments; test installation with isolated short-lived harness grants, never a hardcoded permanent grant.
5. SourceForwarder requires validated source assignment, local export and valid observation on every forward. Resolve peer endpoints/credentials from trusted config. Subscribe only approved local observations, never peer ingress; publish unchanged source identity/timestamps in the routing wrapper to A over TLS. Use separate local and peer clients; close unused connections/subscriptions and discard stale pending work after withdrawal/expiry.
6. Report sensor freshness separately from agent liveness and peer connectivity. Ordinary health does not upload continuous sensor payloads to Ubuntu. Keep a fresh local cache for authorized read_local RPC and a bounded correlated local MQTT snapshot request/reply path. Snapshot creates no forwarding grant and changes no stable controller input.
7. Ubuntu alone verifies the integrated board association. Do not add agent-controlled verified bits or send provider credentials/proof in sensor payloads. A WSL-hosted virtual board may represent B but does not establish that Lightning Rod runs on B or physically sourced these observations.
8. Test B local count 25 before federation; wrong mapping permits no authorized stream. Wait for A's install ACK before the coordinator offers B's grant. Keep B sampling through mapping withdrawal and capture last forward plus later local-only sample. Test silence, peer loss and WAMP loss separately, including restart boot IDs, duplicate delivery, delayed poll/ACK and reconnect backlog. QoS 1 is not exactly-once: distinguish publication attempts from destination deduplicated acceptance.

## Scope and tooling

- Not authorized: dashboard, central relay, reverse flow (A -> B), dynamic ACL subsystem or HA. Propose, do not build.
- Use the tested platform dependency locks from the shared packaging owner (Windows A); report compatibility changes before editing shared metadata.
- B PowerShell preflight/start/stop scripts target exact processes (by recorded PID or unique command line), never broad name kills, and never take passwords on the command line.
- Keep credentials, private keys, local configs and raw private logs out of Git; commit only sanitized fixtures and `configs/domain-b.example.yaml`.
- Contribute Windows/Linux CI-safe contract and unit tests; never label mocks as real LAN tests.

## Checks and handoff

Use the common sensor/light/controller package from A; do not implement a separate B simulator. E1 must keep running with domain-b configuration and no Ubuntu. Return commit ID, changed modules/interfaces, tests run with environment and evidence class, actual dependency versions, sanitized logs, E1–E4 status and unresolved blockers (use `sdio-handoff`). Measure cross-host latency only after clock-skew verification. Verify no peer writes to A stable input/light commands; a single-host mock cannot prove this LAN ACL behavior. Do not start application implementation merely because this skill is loaded.
