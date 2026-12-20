# Windows A implementation plan — OpenCode

## Confirmed deployment and scope

- Windows A: this OpenCode session; Intersection A, native Mosquitto A and edge processes.
- Windows B: Claude Code; Intersection B, native Mosquitto B and edge processes.
- Ubuntu management: Claude Code inside WSL2 on Windows A; Crossbar, coordinator, SQLite, K3s and reconciler.
- Three logical environments on TWO physical PCs. Do not describe WSL2 as a third independent physical PC.
- Network: private LAN supplied by an external phone hotspot or router, not either Windows PC. Exact device, addresses, client isolation and WSL exposure remain to be verified.
- Continuous data: Sensor B -> Broker B -> Agent B -> Broker A -> Agent A -> stable local input -> Controller A. Ubuntu is control-plane only, except authorized one-shot snapshots.
- Both Windows environments run the SAME edge implementation with different config. No AgentA/AgentB forks.

## Governing documents

Read docs/implementation-specification.md, docs/detailed-software-design.md and diagrams 01–06. The specification governs wire formats, topics, RPCs and lifecycle; diagrams describe internal design. All are proposed, not evidence of working deployment.

## Current repository baseline

README and edge modules are empty, root main.py is a greeting, dependencies are absent, and no tests were found. .python-version is 3.12 while pyproject.toml allows 3.11+. Current project files are untracked: preserve them and coordinate an initial reviewed commit. Do not delete the skeleton without reviewing its intended role.

## Ownership

Own packaging, common contracts, reusable local simulation, destination mapper, Windows A broker/configuration, and shared integration coordination.

Primary paths:
- pyproject.toml; requirements/ or another agreed locking layout; README.md; .gitignore
- src/sdio_federated_iot/common/{models,config,topics,errors,logging,clock}.py
- src/sdio_federated_iot/domain/{sensor,light,traffic_controller,input_mapper}.py
- configs/domain-a.example.yaml; configs/mosquitto/ A templates
- Corresponding unit/contract tests; docs/setup-windows.md

Windows B owns mqtt_client.py, wamp_client.py, agent.py, forwarder.py and request.py. Ubuntu owns federation/, sdio/, Kubernetes and external integration. Agree adapter interfaces before dependent work; do not edit another owner's files without coordination.

## Gate 0 — topology and networking FIRST

1. Connect both Windows PCs to the same external phone hotspot/router. Record exact device, adapters, subnet, Windows versions and WSL version. Check client/AP isolation explicitly; the same SSID alone does not prove peer reachability. Record actual addresses; do not assume DHCP reservations or .lab DNS exist. Prefer DHCP reservations when supported; otherwise document address discovery and configuration refresh after reconnect. Check hotspot auto-off and power-saving behavior.
2. Verify B -> A temporary TCP listener, then authenticated MQTT/TLS on A:8883. Restrict Windows firewall rules to appropriate interfaces/source addresses; hotspot adapters may be classified Public. Never disable the firewall globally.
3. Coordinate with Ubuntu owner to select and test WSL mirrored networking if supported and suitable; otherwise use explicit NAT forwarding/routing. Mirrored mode is not proof of LAN reachability. Verify Windows/Hyper-V firewall and WSL listener binding.
4. Verify BOTH A and B -> Ubuntu WSS, initially host-mode and later deployed K3s endpoint. Test from B explicitly: localhost success on A is insufficient.
5. If NAT forwarding is chosen, scope listeners narrowly, record WSL address changes and provide refresh/cleanup instructions. Avoid forwarding Kubernetes API to the LAN. Select ONE supported exposure path rather than silently maintaining alternatives.
6. Verify hostname/IP certificate SANs against the actual addresses clients use. Use trusted configuration, not arbitrary peer endpoints supplied by requests.
7. Check Windows/WSL clock offsets and document hotspot sleep/disconnect behavior. If peer isolation blocks B -> A, fix the LAN or request an explicit architecture decision; do not silently introduce a central relay.

Exit: actual peer MQTT and WSS positive/negative authorization smoke tests pass. Do not run broad exposure/install commands without reviewing settings and permissions.

## Gate 1 — shared contract checkpoint

Agree and publish a reviewed common-contract commit before sessions implement dependent code:
- Strict Observation, RouteEnvelope, flat WAMP Assignment, Ack, config and error models; canonical topics and exact RPC URIs.
- Internal grouped binding models convert explicitly to/from flat wire assignments.
- Restrict ordinary IDs; handle Kubernetes UID separately as opaque validated text, with topic-segment safety checks.
- Lease application/renewal receives local poll-start monotonic time and authenticated session; never compute deadline from reply arrival.
- Removal ACK contract retains withdrawn UID/revision/role/session until ACK or cleanup resolution.
- One coordinator-owned binding resolver; agreed destination/source grant validity and restart rules.
- Shared JSON fixtures for registration, poll, ACK, snapshot, intent and status, including malformed cases.
- MQTT transport contract includes QoS, retain, expiry, connect/SUBACK readiness and asynchronous completion semantics, not just publish(topic, bytes).

## Build sequence

M1: configure importable src package and Python 3.12 baseline; implement deterministic sensor, models and topic tests. Implement bounded timing policy and GREEN/YELLOW/RED simulation with injected clocks, then MQTT shells using B-owned adapter. Run independently on both PCs. Missing local sensor means fixed timing.

M2: implement DestinationMapper with exact ingress checks, current session/revision, independent monotonic lease expiry, source timestamp validation, bounded boot/sequence deduplication and unchanged wrapper publication. Test temporary grants only in an isolated test harness; no production authorization bypass.

M3: integrate shared DomainAgent and source forwarding. Publish non-retained revoke status; controller drops matching revoked revision or falls back within its reception timeout. Recheck session/revision/expiry after asynchronous operations. Test delayed installation completion after revoke.

M4: integrate real IOFlow enable/disable/re-enable/delete. Controller A must keep the same PID and unchanged configuration. Configured and dataFresh remain separate.

M5/M6: run faults and collect sanitized evidence. Freeze tested dependencies and document reproducible startup.

## Approved strengthening work

- Propose a repository-root AGENTS.md as shared cross-tool instructions, with CLAUDE.md explicitly directing Claude sessions to read it. Verify the tools actually load/read the instructions. Include topology, module ownership, contract approval and no secret logging. Creation belongs to implementation mode.
- Add Windows/Linux CI for unit/contract tests and schema checks without requiring lab hardware. Keep real LAN integration distinct.
- Generate platform-appropriate dependency locks after smoke tests; isolate Crossbar compatibility if necessary.
- Extend .gitignore for local configs, secrets/private keys, kubeconfigs, SQLite sidecars, caches and private logs; retain sanitized examples and evaluation data intentionally.
- Add PowerShell preflight/start/stop scripts with explicit component targeting, no embedded credentials and safe cleanup.
- Coordinate reviewed SQLite constraints/migrations with Ubuntu owner; do not independently change the database contract.

## Acceptance and evidence

- E1: both local loops run for 10 minutes with management stopped; no invalid phase transitions.
- E2: authorized snapshot, denied request without metadata leakage, no stable-input change.
- E3: activation target <=10 s on healthy LAN; prove B -> A TLS connection and correlate accepted samples; no steady observations relayed over WAMP; disable/delete effective without app restart.
- E4a: stop ONLY Sensor B; A falls back within 5 s after last accepted sample plus recorded tolerance; recover on valid revision.
- E4b: stop project management services or WSL while leaving Windows A broker/edge and peer LAN running. Existing grants may persist briefly, then expire. NEVER shut down Windows A and call that an isolated management fault.
- Reject unassigned ingress, stale revisions, duplicates, replay backlog and unauthorized direct stable-input/light-command writes.
- Record clock skew before cross-host latency claims; report actual repetitions, median/p95/failures and exact fault scope.

## Handoff rules

Use a shared reviewed contract commit and separate focused feature branches. Exchange commit IDs, changed interfaces, tests and blockers. Do not run destructive Git commands or overwrite untracked work. No additional device-management dashboard, extra central MQTT broker, bidirectional MVP, dynamic ACL subsystem or HA redesign is included.

## Integrated run · two PCs, three environments

Follow [§12 of the implementation specification](implementation-specification.md#12-stack4things-and-crossplane-integration-gate) and [the design rationale](detailed-software-design.md). Windows A and B join the same private external hotspot or router. Ubuntu WSL2 shares PC A. Verify isolation, reachability and clocks first. The integrated run connects one verified board to intersection-b/sensor-b. An isolated synthetic run is useful for debugging and must be labelled separately.

| Checkpoint | Responsibility and evidence |
|---|---|
| Baseline | Keep Mosquitto A and the light native on Windows. Set local count to 10. Expect a 12 s next-green request without remote input. |
| Destination | Install exact ingress for the current UID and revision. ACK only after the subscription succeeds. Reject traffic before activation, stale revisions, expired leases and duplicates. |
| Positive | For a fresh count of 25 at B, record sequence and accepted monotonic time, mode and 17 s next-green request. Changes apply at phase boundaries. |
| Negative | Keep A and B running. Ubuntu removes the board association while B continues sampling. Reject late input after cutoff, clear cached remote state on revoke or expiry and record return to 12 s. Test silence separately at the 5 s freshness bound. |
| Recovery | Prove fresh installation after rebind. Stop only WSL2 for the management fault. Preserve native edge logs and verify both local loops survive. |

A owns no provider credentials. Correlate records with B and Ubuntu by flow UID, revision, boot ID and sequence. Measure local intervals with a monotonic clock.
