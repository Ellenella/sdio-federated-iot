# Ubuntu WSL2 management implementation plan — Claude Code

## Confirmed topology

Ubuntu is a WSL2 environment ON WINDOWS A, not a third independent physical PC. The project has three logical environments on two physical hosts:
- Windows A: OpenCode; native Intersection A broker and edge application.
- Windows B: Claude Code; native Intersection B and shared agent/transport/source implementation.
- Ubuntu WSL2 on A: this Claude Code session; management only.

Private hotspot LAN connects the Windows PCs. Continuous observations travel directly B -> A over MQTT/TLS. Ubuntu hosts Crossbar/WAMP, coordinator, SQLite, K3s and reconciler; only authorized one-shot snapshots may return observations through the coordinator. No project MQTT broker or continuous relay here.

Read docs/implementation-specification.md, docs/detailed-software-design.md and diagrams 01–06. Follow their security/lifecycle contracts and do not claim their proposed services or provider operation already work.

## Ownership

- src/sdio_federated_iot/federation/{coordinator,registry,policies,assignments,store}.py
- One coordinator-owned pure binding resolver; agree its final module path once
- src/sdio_federated_iot/sdio/{controller,reconcile}.py
- configs/{management,policies}.example.yaml; configs/crossbar/
- kubernetes/; crossplane/; integrations/stack4things/ after API verification
- Management tests, Bash preflight/start/stop scripts, docs/setup-ubuntu.md and coordinated experiment protocol

Windows A owns common models/config/topics/logging/clock and packaging; Windows B owns edge MQTT/WAMP adapters and shared agent. Propose shared changes rather than making incompatible copies.

## Gate 0 — WSL and hotspot feasibility

1. Inventory Windows/WSL versions, Ubuntu release, CPU/RAM/disk available to WSL, networking mode and systemd support. Verify K3s node readiness and non-root kubeconfig; do not assume prior readiness remains valid.
2. Coordinate one exposure design with Windows A owner: mirrored networking if supported and verified; otherwise explicit NAT forwarding/routing. Test Windows/Hyper-V firewall and actual listener bindings. Do not assume mirrored mode, localhost forwarding or a WSL IP guarantees B connectivity.
3. Prove BOTH Windows A and B can reach authenticated WSS, first host mode (proposed 8443), then final K3s exposure (proposed NodePort 30443). A NodePort inside WSL is not automatically exposed through Windows NAT. Record actual path and ports.
4. Plan trusted DNS/hosts or stable configured addresses; certificates must match names/IPs clients actually use. If NAT WSL addresses change, provide controlled refresh and cleanup instructions.
5. Keep Kubernetes API, SQLite and internal services off the hotspot. Expose only required scoped WSS access. Do not globally disable firewalls or TLS checks.
6. Verify clock skew Windows A/B/WSL, WSL resource limits, host sleep behavior and restart persistence. Test K3s/Crossbar compatibility on the actual environment; record failures before expanding scope.
7. Start the real Stack4Things/Crossplane provider investigation now, including memory/port/runtime requirements; do not reserve it for the final milestone.

Exit: peer B -> A MQTT and both agents -> Ubuntu WSS smoke/negative permission tests pass jointly with Windows owners. An isolated management outage is a service/WSL stop with Windows A edge/broker left running. Host A shutdown is a compound management+destination failure.

## Gate 1 — freeze contracts

Contribute management JSON fixtures and review the shared-contract commit before dependent implementation. Resolve:
- Flat wire Assignment versus grouped internal RouteBinding conversion.
- poll-start timing context for endpoint deadlines, conservative destination validity for source grants, and cleanup upper bounds.
- Removal ACK retries after an assignment disappears from authoritative snapshots.
- Kubernetes UID versus ordinary restricted identifier validation.
- One binding resolver and one effective-route allocator, both coordinator-owned.
- Reconciler sync freshness/idempotence, current UID/generation status patching, and finalizer-before-grant behavior.

## M1 — policy, registry and storage

- Default deny for discover/snapshot/stream; local export can deny even when central policy allows. Authenticated exact WAMP URI context establishes domain identity, never an arbitrary payload domain.
- Approved inventories, canonical resource identity, one active agent session per domain. Distinguish agent liveness from sensor freshness.
- One logical SQLite writer, parameterized short transactions, foreign keys on every connection and durable revision before grant. Never await RPC inside a transaction.
- Implement approved hardening through versioned migrations: real ACK-domain FK if domain tombstones are retained; nonnegative revision and valid phase/operation constraints. Agree resources as canonical current resource data and inventory_json as registration snapshot. Review compatibility before changing the four-table contract; do not add normalized history tables or PostgreSQL without a new requirement.
- Enforce target-slot uniqueness in serialized allocation; retain healthy existing binding and select new sources deterministically.
- Test migration on temporary databases, FK failures, rollback and atomic revision/ACK updates.

## M2/M3 — coordinator and assignment lifecycle

- Crossbar authenticates roles and routes calls; Python implements registry, policy, snapshots and route lifecycle. Pin a working Crossbar/runtime combination, separately from application environment if needed.
- Persist new route revision; offer destination assignment; accept only current-session/revision install ACK; only then offer source assignment bounded by destination and intent validity.
- Full assignment snapshots; same-revision renewal is idempotent. Validate ACKs, reject stale sessions/revisions and bound retries.
- Fresh intent validity 10 s; max assignment lease 10 s, additionally capped by remaining verification lifetime in integrated runs (§12), initial polls 1 s and K8s lists 2 s, subject to measured validation. Record grant upper expiry bounds even if replies are lost. Expiry/sweep must not depend on transport success.
- Withdraw on disable/delete/export/policy denial or invalid dependency. Cleanup requires actual removal ACKs or conservative old-grant expiry. No overlapping effective revisions for one slot.
- Coordinator restart marks state unverified; require new registrations and fresh K8s sync, then increment revisions before reactivation. DB loss fails closed. Never reuse persisted monotonic deadlines.
- Snapshot authorizes then calls producer's bounded fresh-cache RPC; no forwarding assignment and no continuous telemetry upload during health polling.

## M4 — Kubernetes reconciler

- Implement namespaced IOFlow CRD/status, namespace/RBAC, examples and validation from the specification; verify manifests on actual K3s.
- Single controller/reconciler instance, single coordinator writer; Recreate strategy where specified.
- Persist own cleanup finalizer before offering live intent. Failed list is NOT empty desired state. Include deleting resources as disabled until cleanup completes.
- Serialize fresh list/sync requests; old duplicate request IDs do not renew intent authority. Re-read Kubernetes after transport failure rather than replaying obsolete desired snapshots.
- Patch only status for current UID/generation; handle 409 conflicts. Remove only project finalizer after cleanup proven. Never remove finalizers to conceal failure.
- Keep configured/dataFresh/cleanupComplete distinct. Report management failure honestly; do not fabricate endpoint state.

## M5 — deployment and resilience

After host-mode integration passes, deploy management on K3s with persistent SQLite volume, appropriate service identities, ConfigMaps/Secrets, verified TLS names and WSS exposure through the selected WSL path. Pin images/digests, readiness based on real functionality, and measured resource limits. Keep Stack4Things internal services separate by default.

Test sensor silence, agent reconnect, intent-sync absence with live coordinator, lost replies/ACKs, policy revoke, offline delete, coordinator restart, restored SQLite and explicit DB-loss fail-closed behavior. Exercise WSL stop/start while Windows A edge remains running. Verify no expired grants accepted and fresh revision recovery.

## External integration gate

R09 and R10 are required for an integrated result. Use the existing provider first. Verify on WSL2 and report missing capabilities explicitly. Do not create a replacement provider or assume support for writes from a README.

## Approved strengthening and delivery

- Follow shared AGENTS.md and Claude reference instructions; explicitly read them.
- Contribute Linux/Windows CI-compatible unit, contract, SQL and schema checks; run actual K3s/LAN tests separately.
- Lock verified platform dependencies and isolate Crossbar conflicts. Do not commit credentials, kubeconfigs, SQLite or private logs.
- Supply Bash preflight/start/stop and recovery/backup instructions, coordinated with A-side WSL exposure scripts. No automatic broad firewall changes or secret-bearing command lines.
- Back up SQLite and K3s desired state separately; document restore and verify fail-closed behavior in controlled tests.
- Capture sanitized UID/revision/session-correlated logs, actual topology, versions, clock skew and repeated E1–E4 measurements. Distinguish targets from results; record failed trials.

Return focused commits, interface changes, test environments/results and blockers. No additional device-management dashboard, central data relay, extra project broker, bidirectional MVP, dynamic ACL subsystem or high-availability redesign is included.

## Integrated run · two PCs, three environments

Follow [§12 of the implementation specification](implementation-specification.md#12-stack4things-and-crossplane-integration-gate) and [the design rationale](detailed-software-design.md). Windows A and B join the same private external hotspot or router. Ubuntu WSL2 shares PC A. Verify isolation, reachability and clocks first. The integrated run connects one verified board to intersection-b/sensor-b. An isolated synthetic run is useful for debugging and must be labelled separately.

| Checkpoint | Responsibility and evidence |
|---|---|
| Infrastructure | Pin provider and image, capture actual CRDs, validate disposable virtual board and Lightning-Rod identity, then restart provider and check for duplicates. Verify resource limits and WSL2 persistence. |
| Admission | Own the read-only verification adapter and BoardVerifier. Configure the approved scoped ID mapping outside inbound inventory. Reject incorrect ID first. Prove no discovery disclosure, snapshot or grant before eligibility. |
| Activation | Trace managed UID and external board ID to resource key, policy result, flow UID, revision, A ACK, B ACK and first accepted sequence. A Ready phase alone cannot prove delivery. |
| Failure | Withdraw only the association. Record last valid evidence, stop renewals, remove reachable assignments and collect endpoint records after expiry. Correct mapping, reverify and reinstall in order. |
| Teardown | Delete the IOFlow first. Prove cleanup and board survival, remove mapping, then clean only the lab board. Report remaining resources and failed checks. |

Review IoTronic UI coverage before adding monitoring. Show the joined identity, status, reason and evidence age. Never grant the presentation layer broad cluster access. Record the provider operation demonstrated, including any observation-only limitation.
