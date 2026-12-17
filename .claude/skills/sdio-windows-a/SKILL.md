---
name: sdio-windows-a
description: Implement and validate Windows A shared SDIO contracts, packaging, reusable local traffic simulation and destination input mapping for the OpenCode workstream.
---

# Windows A / destination workstream

## Read first

Read [shared rules](../../../AGENTS.md), the [A plan](../../../docs/implementation-windows-a.md), [specification](../../../docs/implementation-specification.md) §§5–7, 9.4, 11–14, and [design](../../../docs/detailed-software-design.md) edge/shared views. Confirm native Windows A; Ubuntu WSL2 shares this host but is a different environment.

## Ownership and workflow

1. Inspect working-tree state without overwriting user work. Own packaging/common modules and `domain/sensor.py`, `light.py`, `traffic_controller.py`, `input_mapper.py`, A config/tests. Coordinate shared model and adapter interfaces with B/Ubuntu; use the contract-review skill for cross-owner contracts. Intended module paths do not imply runnable entry points exist.
2. Follow the smallest runnable slice: importable Python 3.12 package, strict model/topic tests and deterministic sensor. Then implement the timing policy and legal light phases with injected clocks; connect through B-owned MQTT adapter when available. Run the same code on both PCs through configuration, not A/B forks.
3. Keep Mosquitto A, sensor, controller and light native Windows processes, outside WSL. Controller knows its stable local input, not a peer broker or provider credentials. Missing local data selects fixed timing; remote input affects only bounded future phase duration, never immediate remote actuation.
4. DestinationMapper admits only exact configured ingress, current UID/revision/session, unexpired lease, expected source/resource/target/schema, fresh UTC source data and bounded boot/sequence deduplication. Preserve the observation wrapper on local publication. Prefix ACL admission alone is insufficient. Install ACK follows actual successful subscription, not the subscribe call.
5. Serialize route changes on the owning asyncio loop; Paho threads enqueue immutable events. Recheck state after awaited installation. Reject stale completions and late/queued samples after revoke/expiry. Same-revision renewal uses the corresponding poll-start deadline without resubscribing. Timers must run without WAMP.
6. Clear matching cached remote input on revoke and fall back after the local timeout if notification is missed. Test malformed messages, wrong ingress/source, duplicates, restart, expired grant, lost revoke and old revision rejection; classify fake transport tests honestly.
7. In integrated tests use Ubuntu's verified admission; A cannot self-assert board proof or acquire provider credentials. Baseline A count 10 requests next green 12 s; fresh B count 25 requests 17 s, applied only at legal phase boundaries. Withdraw association while B still samples and prove accepted cutoff plus return to local timing. Rebinding uses fresh authorization/revision as required.
8. Keep package/locks and role-specific examples reproducible; do not insert actual credentials or install untested dependency versions as a claimed validated stack. Only modify files in requested implementation scope.

## Checks and handoff

Report actual unit/component tests and any B/Ubuntu-dependent checks not run. E1 requires both native loops without management; E3 requires unchanged Controller A PID/config across IOFlow changes. A shutdown is NOT an isolated Ubuntu fault. Include changed contracts, required peer commit/interface, blockers and next owner. Do not start application implementation merely because this skill is loaded.
