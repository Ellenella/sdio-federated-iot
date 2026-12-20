# Contract review: Gate 1 — A's contracts vs Windows B handoff and Ubuntu provisional-ubuntu-v1

Date 2026-12-17. Reviewer: Windows A workstream (Claude Code on Windows A, by user agreement). Method: `/sdio-contract-review`. Inputs: specification v1.0 §§6, 8, 12; A's code in this checkout; the Windows B handoff as summarized in `milestone-plan-2026-12-17.md` §3 (B's files are not on PC A); Ubuntu's handoff and `src/federation/contracts.py` in the WSL checkout (`~/DS/sdio-federated-iot`, read-only).

**Status: PROPOSAL.** Nothing here is agreed by B or Ubuntu. The specification governs wire formats; where a peer needs something the spec lacks, it is listed as a proposed amendment, not adopted silently.

Evidence level of everything below: **U** (unit, fake clocks, in-process, Python 3.14.4 on A). No transport, LAN, Crossbar or provider evidence.

## 1. What A changed in this slice

| Item | Change | Files |
|---|---|---|
| C1 | `DestinationMapper.route_health()` returns the §8.2 destination report (`uid`, `revision`, `role`, `accepted_count`, `last_valid_sample_age_ms`), per revision, on the agent's monotonic clock; expired and dormant routes are not reported. A's `install_destination(..., session_id, poll_started_monotonic) -> InstallResult` signature is kept. | `domain/input_mapper.py` |
| C3 | `DomainConfig` accepts B's keys as optional: `mqtt.agent_credential_ref`, `mqtt.requester_credential_ref`, `wamp.ca_ref`, `peers.<domain>.{host,port,identity,credential_ref,ca_ref}` (self-peer and unknown domains rejected). Added `configs/domain-b.example.yaml`. | `common/config.py`, `configs/` |
| C5 | `paho-mqtt==2.2.0`, `autobahn==26.11.2` declared (B's tested pins; **not installed or run on A**). pydantic floor raised to 2.11. | `pyproject.toml` |
| C6 + fixtures | New `common/control.py`: strict models for register, poll (discriminated source/destination route health), discover, snapshot, `read_local`, snapshot response (exactly one of `observation`/`error`), local snapshot request. 15 valid + 22 malformed fixtures. | `common/control.py`, `tests/fixtures/contracts/` |
| Bug fix | Nested models serialized `schema_` instead of `schema` (e.g. the `Observation` inside a re-serialized `RouteEnvelope`). Fixed with `serialize_by_alias=True` on `ContractModel`; regression test added. The mapper was unaffected (it republishes raw bytes), but B's forwarder would have emitted a non-spec key. | `common/models.py` |

Tests: 259 → 326 passing at the first commit; 405 (+1 POSIX-only skip) after the local-loop, destination-endpoint and Gate 2 tooling work (`pytest`, see §5).

## 2. Ubuntu provisional-ubuntu-v1 against spec §8 — wire conflicts

Ubuntu wrote its slice without the spec (its checkout lacks `docs/`). Internal names may differ from the wire (spec: "keep internal grouped binding names distinct from flat WAMP wire fields"), so the fix is mostly in Ubuntu's `to_wire()`/parsers, not its state machine.

| # | Topic | Spec v1.0 (A implements) | Ubuntu provisional | Proposed resolution |
|---|---|---|---|---|
| U1 | Procedure URIs | `sdio.domain.{d}.register/poll/ack/discover/snapshot`, `sdio.agent.{d}.read_local`, `{d}` ∈ `a`,`b` | `sdio.coordinator.v1.register/poll_assignments/ack_route/discover/request_snapshot`, `sdio.agent.v1.<domain>.read_local` | **Use spec URIs.** Per-domain `sdio.domain.{d}.*` is what lets Crossbar `match=exact` bind identity to the URI, which Ubuntu's router config already wants. |
| U2 | `controller_sync` | `sdio.controller.sync`: registered by **coordinator**, callable only by **reconciler** | `sdio.agent.v1.<domain>.controller_sync`, agent-registered | **Spec wins.** Agents register only `read_local`. Remove the agent-side reservation (answers Ubuntu handoff 3.6 last bullet). |
| U3 | Assignment fields | `uid, generation, revision, role, source_domain, source_resource, target_domain, target_slot, schema, source_topic, peer_endpoint{host,port}, ingress_topic, max_age_seconds, lease_seconds` | `flow_uid, flow_generation, route_revision, …, destination_domain, destination_target, …, session_id, domain_id, offer_seq`; **missing** `source_topic`, `ingress_topic`, `peer_endpoint`, `max_age_seconds` | **Spec names on the wire.** A's mapper cannot install without `ingress_topic`/`max_age_seconds`; B's forwarder needs `peer_endpoint` (validated against its trusted `peers` config). `session_id` belongs at the response level only. |
| U4 | Board evidence in assignments | §12: keep management evidence out of MQTT/WAMP payloads unless a contract change is approved | `admitted_provider_scope`, `admitted_managed_uid`, `admitted_external_board_id` in each assignment | **Remove from the agent wire.** Persist the admitted tuple in SQLite (Ubuntu already does). Agents must not see or depend on it. |
| U5 | Poll response envelope | `{session_id, assignments}`; errors are WAMP error URIs (`sdio.error.stale_session`, `.unavailable`, `.timeout`, …) | `{contract, outcome, assignments, removals, detail}` with `outcome` ∈ ok/timeout/error/not_registered | **Spec envelope.** A timeout/error is signalled as a WAMP error, never as a result, so "non-authoritative" is unambiguous. `not_registered` → `sdio.error.stale_session` (agent re-registers). |
| U6 | Removals | Implicit: a route missing from a successful full response is removed; agent ACKs with `operation:"remove"` | Explicit `removals` list; ACK `kind:"removal"` | **Spec.** ACK field is `operation` ∈ `install`/`remove`. Coordinator keeps the withdrawn UID/revision/role/session until the remove ACK or cleanup bound (A plan, Gate 1). |
| U7 | Identifier rule | ordinary IDs `^[a-z0-9]+(?:-[a-z0-9]+)*$`, 1–64 chars (single hyphens) | `^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$` (≤63, allows `--`) | **Adopt the intersection:** single hyphens **and** ≤63 chars (DNS-label safe for K8s names). All canonical IDs (`upstream-traffic`, `remote-input-1`, `controller-a-remote-input`) pass both. A will tighten its max length to 63 once agreed; Ubuntu adds the no-`--` rule. Flow UIDs stay a separate opaque rule. |
| U8 | Snapshot correlation | `request_id` (UUID) everywhere; `read_local` gets `{resource_id, request_id}` | `correlation_id` | **`request_id`.** It is also the local MQTT response topic segment. |
| U9 | `lease_seconds` range | example 9; A accepts 1–10 | int, can be 0 when the destination lease shrinks | **0 is never sent.** A route whose grant would be 0 is omitted (→ removed). This also answers B's question 5. Keep 1–10; revisit only if Ubuntu needs >10. |

## 3. Proposed spec amendment (needs all three owners)

**A1 — `offer_seq` on renewals (Ubuntu U3/U6).** Ubuntu needs to know the destination applied a *specific* renewal before extending the source grant (source grant ≤ conservative destination validity). The spec's install ACK carries only UID/revision, so a renewal ACK is indistinguishable from the original install ACK.

Proposal: add optional `offer_seq: int ≥ 0` to `Assignment` (monotonic per route revision, per session) and to `Ack` (echoed for `operation:"install"`; absent for `remove`). Agents ACK each renewal. Old agents that never echo it get the fail-safe behaviour Ubuntu already described (source lease shrinks to the lower bound and the flow stops, never continues on stale proof).

A has **not** implemented A1: `ack.removal.offer_seq.invalid.json` documents today's strict rejection. If agreed, the change is two optional fields plus fixtures, and the mapper's same-revision renewal already preserves state.

## 4. Open between A and B

| # | Topic | State / proposal |
|---|---|---|
| C1 | Destination port | Done on A's side (§1). B's agent passes poll-start monotonic time and maps `InstallResult.accepted` to the ACK `result:"ok"`; other outcomes map to `stale_session`, `stale_revision`, `slot_conflict`, `invalid` (and `LEASE_EXPIRED` → `timeout`). |
| C2 | Publisher return | **Proposal:** `publish(...) -> None`, raising `UnavailableError` when the client is not connected (CONNACK not received) or the publish is refused locally. Install ACK (`ok`) is sent only after SUBACK with granted QoS ≤ 2 for the exact ingress topic — and, per B's finding, ACL rejection is detected **by delivery**, not SUBACK. Not implemented; needs B's agreement. |
| C3 | Config keys | Accepted as optional, provisional. B to confirm placement (`mqtt.*_credential_ref` vs top level) against its own file; `domain-b.example.yaml` here is A's reconstruction. |
| C6 | Snapshot error body | `{"code": "<sdio.error.* URI>", "message": <sanitized str|null>}` — **provisional until Ubuntu confirms**. |
| C7 | Session change | A keeps a same-revision route **dormant** (dedup retained until its old deadline) and reactivates it only on an install from the new session; B drops everything. **Recommendation: A's behaviour.** It still stops acceptance immediately (no data flows on the old session), but avoids accepting replayed QoS-1 duplicates after reconnect. The spec's "new registration … clears ACKs and triggers reinstallation" is satisfied: the coordinator still re-offers and requires a new ACK. Needs B's agreement. |

## 4a. Local-application contracts added by A (A-owned, both domains)

Spec §7.1 fixes these topics but not their payloads. A owns controller and light, so these are A decisions, reviewed here so B runs the same code:

| Topic | Model (`common/models.py`) | Notes |
|---|---|---|
| `domains/{d}/actuators/{light}/commands` | `LightCommand {light_id, next_green_seconds, mode}` | Next-green request only; no phase field (forced phase is rejected as an extra key). Light rejects out-of-range, foreign-light and non-strict payloads and keeps its schedule. Re-sent on change and every 5 s. |
| `domains/{d}/actuators/{light}/state` | `LightState {light_id, phase, green_seconds}` | Published on every transition. |
| `.../inputs/upstream-traffic/status` | `InputStatus {flow_uid, assignment_revision, active:false, reason}` | The shape the mapper already publishes (spec §7.4 example); now validated by the controller. |

**Bus port (`common/bus.py`, proposal for C2):** `publish(topic, payload, *, qos=1, retain=False) -> None` (raises `UnavailableError` when not connected) and `async subscribe(topic, handler, *, qos=1)` that returns after SUBACK; handlers run on the owning asyncio loop. B's `mqtt_client` either matches it or gets a thin shim — A will not fork B's adapter.

**Controller change (spec §7.4 compliance):** a local reading older than the reception timeout (5 s, the config's single `remote_timeout_seconds`) now counts as a missing sensor, selecting fixed timing. Before, the last local count was used indefinitely after the sensor stopped.

## 4b. Seams for Windows B's agent and MQTT adapter (A-owned side done)

**MQTT adapter (B implements, one function):** `domain/mqtt_client.py` exposes
`async def connect_local_bus(*, host, port, client_id, username, password) -> MessageBus`, returning after CONNACK, with `close()`. `MessageBus` = `publish(...) -> None`, `async subscribe(topic, handler, *, qos)` (after SUBACK; raise `UnavailableError` on refusal), `async unsubscribe(topic)` (after UNSUBACK); handlers on the owning asyncio loop. A's `domain/process.py` calls only this; until it exists the processes exit with code 3.

**Destination endpoint (A implements, B's agent calls)** — `domain/destination.py`:

| Call | When | Returns |
|---|---|---|
| `await begin_session(session_id)` | after each successful `register` | – |
| `await apply_poll(poll_response, poll_started_monotonic=...)` | only after a **successful** poll; never on timeout/error | `list[Ack]` to send (removals first, then installs/renewals) |
| `await install(...)` / `await remove(uid, revision, session_id=...)` | finer-grained alternative | `Ack` |
| `route_health()` | when building the next poll | destination entries for `route_health` |
| `run_sweeper(stop_event)` | task started once; runs without WAMP | – |

Install ACK `ok` is produced only after SUBACK; an install whose route was revoked/expired or whose session changed during the SUBACK wait returns `timeout`/`stale_revision`/`stale_session` and releases the subscription. Failed SUBACK → `unavailable`, retried on the next renewal without a new revision.

**Credential references** (`common/secrets.py`, proposed for all three): a ref name is an env var holding a **file path**; MQTT file = `{"username","password"}`, WAMP ticket file = one line, CA ref = PEM path. Per-process refs `<local_credential_ref>_<ROLE>`; the username must equal the role identity.

## 5. Tests actually run

```
.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider     # Python 3.14.4, pydantic 2.14.4, PyYAML
326 passed

.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider     # rebuilt venv: CPython 3.12.13 (uv), pydantic 2.14.4,
326 passed                                                     # PyYAML 6.0.5, paho-mqtt 2.2.0, autobahn 26.11.2
```

On 3.12 `paho.mqtt` and `autobahn.asyncio.wamp` import; no transport code was exercised.

New: `tests/unit/test_control.py` (every fixture: valid round-trips byte-equivalently with wire keys, invalid is rejected), route-health tests in `test_input_mapper.py`, B-key config tests in `test_config.py`, nested-alias regression in `test_models.py`.

**Not run:** any MQTT/WAMP connection; B's 31 tests (B's code is not on PC A); Ubuntu's tests against these fixtures.

## 6. Next handoff

- **Windows B:** confirm C2, C3 placement, C7; run `tests/fixtures/contracts/*` against the agent's parsers; re-serialize envelopes with the fixed `RouteEnvelope` (or forward raw bytes).
- **Ubuntu:** align `to_wire()`/parsers to U1–U9; reply on A1 and the C6 error shape; obtain the spec docs via the first shared commit (they are missing from the WSL checkout).
- **User:** authorize the first commit so all three checkouts share one revision (Gate 1 exit).
