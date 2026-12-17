---
name: sdio-ubuntu-management
description: Implement and validate the Ubuntu WSL2 SDIO registry, policy, coordinator, durable assignments, board eligibility and Kubernetes IOFlow reconciler for the management workstream.
---

# Ubuntu WSL2 management workstream

## Read first

Read [shared rules](../../../AGENTS.md), the [Ubuntu plan](../../../docs/implementation-ubuntu-management.md), [specification](../../../docs/implementation-specification.md) §§8–12 and 14, and [management design](../../../docs/detailed-software-design.md). Confirm Ubuntu is WSL2 on Windows A, not a third physical host.

## Workflow

1. Inspect environment, systemd/K3s readiness, resources, persistence and existing work read-only. Own `federation/`, `sdio/`, management configuration, external adapters and Kubernetes/Crossplane artifacts. Agree common models/transports with A/B before changes; never create a second route allocator or let the reconciler query SQLite directly.
2. Crossbar authenticates/routes exact WAMP RPCs; Python implements inventory, policies, snapshots and route lifecycle. Bind domain identity from authenticated exact URI context, validate approved inventory and replace old sessions. Local export and default-deny policy apply independently of domain liveness.
3. Maintain one logical coordinator writer and SQLite schema version. Parameterize short transactions, enable foreign keys, persist route revision and compatible ACK changes before any grant. Do not await networks inside transactions. Apply approved hardening through reviewed migrations and test rollback. Kubernetes remains the source of desired IOFlow intent.
4. Install destination first, require current UID/revision/session ACK and conservative lease validity before source grant. Reserve one target slot. Renew identical healthy bindings without revision churn; retire invalidated routes before fresh revision installation. Never accept old ACKs or grant overlapping effective routes.
5. Implement independent expiry/sweep: full fresh sync bounds intent authority; endpoint lease deadlines derive from poll-start; source grant also respects destination validity. Keep conservative grant-validity estimates distinct from upper expiry bounds used for cleanup. Failed RPC/list does not mean authoritative empty state. Missing sync eventually stops renewals.
6. Integrated BoardVerifier/read-only adapter follow §12: operator mapping outside inbound inventory/IOFlow, exact scoped managed UID + external ID + authenticated live board/current provider evidence. Check eligibility before discovery disclosure, snapshots, binding and every renewal. Refresh every 2 s and expire evidence after 6 s as proposed lab defaults; no refresh on failure. Definite mismatch/offline/removed mapping invalidates immediately. Cap both roles by remaining proof (whole seconds, zero means no grant), never query provider in per-sample forwarding, and never silently downgrade to isolated mode.
7. Persist admitted tuple in existing coordinator-owned binding JSON; agent metadata is not proof. Mapping/managed UID change retires the route even without Kubernetes generation change. Restart discards live proof/grants: require fresh proof, registration, intent sync and appropriate new revision. DB loss fails closed. Isolate blocking SDK/SQLite work so timers remain responsive.
8. Reconciler: one instance, persist cleanup finalizer before offering routes; successful fresh list/full sync, including deleting objects as disabled. Duplicate request IDs cannot renew obsolete intent. Patch only status for current UID/generation, retry conflicts, never overwrite spec. Remove only the project finalizer after real removal ACKs or proven conservative expiry; IOFlow deletion must leave its board intact.
9. Keep configured, dataFresh and cleanupComplete distinct; expose truthful Pending/Denied/Invalid/Degraded reasons. Snapshot authorization is bounded and does not install a stream. Use provider-verification and integration-validation skills for real R09/R10 evidence.

## Safety and output

Ask before unapproved deployment, firewall/WSL changes, credential or lifecycle operations. Do not copy upstream broad port exposure, root/default secrets, database repair, destructive cleanup or permissive kubeconfig commands. Report actual tests, migrations, peer dependencies, verified runtime versions, profile and remaining blockers. A Running pod or mock is not integrated success. Do not start application implementation merely because this skill is loaded.
