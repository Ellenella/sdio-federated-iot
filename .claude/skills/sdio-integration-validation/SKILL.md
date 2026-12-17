---
name: sdio-integration-validation
description: Plan and run SDIO E1-E4 and integrated R09-R10 acceptance, negative security and bounded-revocation experiments across both Windows PCs and Ubuntu WSL2 with honest correlated evidence.
---

# SDI/O integration and acceptance

## Read first

Read [shared rules](../../../AGENTS.md), [specification](../../../docs/implementation-specification.md) §§9.4, 12, 14–15, and all relevant machine plans: [A](../../../docs/implementation-windows-a.md), [B](../../../docs/implementation-windows-b.md), [Ubuntu](../../../docs/implementation-ubuntu-management.md). Use actual current contract values rather than remembered timing bounds.

## Preconditions

- Confirm matching contract/code versions, implemented entry points, scoped credentials, reachable transports, certificate identity, clocks and run profile. State which environments this session can actually observe; request peer evidence for the others.
- Explain exact fault action, affected services, expected bound, collection and restoration before execution. Obtain authorization before service/WSL stops, mapping/policy changes, provider writes or packet capture. Use only disposable test resources and permitted lab traffic.
- Distinguish isolated R01–R08 from integrated R09–R10. No silent fallback or mocked provider success. Skills, offline demos and source inspection cannot establish runtime acceptance.

## Experiment sequence

1. **E1 independence:** run both native Windows loops without management for the documented interval. Verify legal phases and local mode. Native A broker/controller must remain outside WSL.
2. **E2 snapshot:** authorized discovery/read returns one fresh correlated B observation; denied request leaks no resource metadata; no stream assignment or controller input change. In integrated profile wrong/missing/expired board proof must also deny access.
3. **E3 route lifecycle:** apply one real IOFlow, record destination install ACK before source grant/ACK, then first valid A acceptance. Distinguish configured from dataFresh. Prove direct B -> A TLS delivery using permitted metadata/log correlation, not plaintext payload capture or central relay. Capture unchanged Controller A PID/config across enable, disable, re-enable and delete. Verify board survives flow deletion.
4. **E4a sensor silence:** stop only Sensor B while agent/brokers remain up; measure A fallback from its last accepted sample with the same monotonic clock. Restore sensor, validate new boot/fresh sequence and new revision if the old route was invalidated.
5. **E4b management:** stop the specifically approved project Crossbar/coordinator or isolate only management connectivity while peer LAN stays available. Streams may briefly survive, then endpoint leases expire. Repeat WSL stop separately for R10d: it also loses S4T/provider proof services. Never shut down Windows A and call it a management-only fault; destination A would also be lost. Do not disable the whole network adapter to simulate management-only loss.
6. **R09 infrastructure:** require provider-verification evidence of the same scoped external identity, real provisioning/connection, restart without duplicates and controlled cleanup. Do not substitute pod readiness or an unrelated board.
7. **R10 joined lifecycle:** incorrect mapping -> no discovery disclosure/snapshot/grant; correct mapping -> trace managed UID -> board ID -> resource key -> flow UID/revision -> A ACK -> B ACK -> accepted boot/sequence. Remove only association (or explicitly test offline board) while B still samples. Record detection, grant cutoff, old-grant expiry, last acceptance and local fallback. Restore proof, reinstall in order, reject old revision and explicitly revoke. Mapping change can retire revision without generation change.
8. Include targeted negatives: disallowed WAMP URI/role, peer write to stable input/light command, unassigned ingress under otherwise allowed prefix, stale session/ACK/revision, duplicate/out-of-order/oversized/malformed observation, expired destination lease, lost revoke/ACK, absent intent sync and slot conflict. Reconnect must not replay a stale backlog. Add only relevant cases to the requested trial scope.

## Evidence and bounds

Record profile, run ID, actual topology, versions, scenario/fault time, expected bound, observed outcome and limitations. Correlate sanitized UID/revision/session reference/boot/sequence. UTC is cross-host evidence only with measured skew; monotonic values are host-local and cannot be subtracted across hosts. Integrated lease cap may be shorter than the 10 s maximum because verification lifetime is separate. Controller fallback after cutoff can require its own reception timeout; do not claim instantaneous revoke.

Report actual repetitions, median/p95 where meaningful, failures and missing evidence. Separate initial provisioning from recurring manual/declarative operations with identical starting inventory/permissions. Keep raw traffic at edges and secrets out of reports. Output pass/fail/not-run per case, measured intervals, failed assertions, restoration state and next owner; never invent central status while management is down.
