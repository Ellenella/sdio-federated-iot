---
name: sdio-contract-review
description: Review SDIO models, topics, RPCs, IOFlow, SQLite and board-admission changes before implementing shared contracts across Windows A, Windows B and Ubuntu WSL2.
---

# SDI/O contract review

## Read first

Paths below are relative to this skill directory. Read [shared rules](../../../AGENTS.md), the relevant sections of the [specification](../../../docs/implementation-specification.md), and the [design](../../../docs/detailed-software-design.md). Inspect actual affected files and fixtures; missing modules are not implemented contracts.

## Workflow

1. Identify the requested change, current environment, module owner and affected peers. Distinguish an internal refactor from a wire/schema/authorization change. Ask before expanding approved scope.
2. Check strict Observation/RouteEnvelope validation, unchanged source identity/timestamps, bounded payloads, ordinary identifier/topic-segment safety and separate Kubernetes UID handling. Keep UML/internal grouped binding names distinct from flat WAMP wire fields; do not casually rename serialized keys.
3. Review registration, poll, ACK, snapshot and controller-sync fixtures together. Authenticated context establishes domain identity. A failed poll/list is not an authoritative empty set. Handle late replies, old sessions, idempotent ACK retries and removal ACK identity retained after snapshot omission.
4. Verify generation != route revision != agent session. Persist revisions before grants; require current destination ACK before source; reserve one target slot without overlapping effective revisions. Renewing a healthy identical route keeps its revision; invalidated recovery requires a fresh revision.
5. Check lease interfaces include poll-start timing. Endpoint deadlines use monotonic clocks and run without WAMP. Source grants are bounded by intent and conservative destination validity. Cleanup upper bounds are not proof of remaining destination validity.
6. For integrated profile, apply specification §12 unchanged: operator-owned scoped mapping, independently verified managed UID/external ID/live board, bounded verification lifetime, eligibility before disclosure/snapshot/grant/renewal, no timeout refresh or silent isolated fallback. Cap grants by remaining proof, retire routes on association change, and persist the admitted tuple without credentials. Keep this management evidence out of existing MQTT/WAMP wire payloads unless a contract change is explicitly approved.
7. Review SQL/CRD changes with Ubuntu owner: versioned migrations, foreign keys, current UID/generation status patching, finalizer-before-grant and flow/board lifecycle separation. Do not create a second desired-state store or route allocator.
8. Add or propose positive/negative shared fixtures, fake-clock expiry tests, stale ACK/session/revision tests, integrated mismatch/expiry tests and migration rollback tests as relevant. Review compatibility before peers implement against changed contracts.

## Output

Report: change and authority; affected owners/files; compatibility/migration; security/expiry impact; tests actually run versus proposed; unresolved decision and next handoff. Do not claim approval, execution, or hardware evidence from a diagram.
