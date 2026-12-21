"""Single coordinator-owned route allocator / revision writer.

Only this module writes routes, revisions, offers, ACK state and slot
reservations. The reconciler never allocates revisions or touches SQLite.

Route lifecycle per (flow_uid, route_revision, role):

    offered --install ACK--> active --withdraw--> retiring --removal ACK--> removed
       |                        |                    |
       +---- upper bound passed without renewal -----+--> expired

Invariants:
- destination first: a source row exists only after the destination's
  install ACK for the same revision; source install ACK requires an active
  destination;
- revisions are persisted before they are served; every served grant is
  persisted (offer_seq, cleanup upper bound) before the poll reply returns;
- one destination slot -> at most one flow, and a new revision is offered
  only when NO effective (offered/active/retiring) route occupies the slot,
  so effective revisions never overlap;
- identical healthy bindings renew without revision churn; anything
  invalidated (session, binding, generation, board tuple/epoch) is retired
  and recovered with a fresh revision;
- grant lease = min(default, max, intent authority, board proof, and for
  source the destination's confirmed LOWER deadline); 0 means no grant;
- upper bounds (served + lease + margin) are used for cleanup only.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Optional

from federation.board_verifier import BoardVerifier
from federation.clocks import MonoClock, SystemClocks
from federation.contracts import (
    DEFAULT_ENDPOINT_LEASE_S,
    DOMAIN_LIVENESS_S,
    INTENT_AUTHORITY_TTL_S,
    MAX_ENDPOINT_LEASE_S,
    MAX_POLL_LATENCY_S,
    UPPER_BOUND_MARGIN_S,
    AckKind,
    BoardMapping,
    InventoryResource,
    ResourceKey,
    RouteAck,
    RouteAssignment,
    RouteRemoval,
    RouteRole,
)
from federation.errors import BoardIneligibleError, PolicyDeniedError, StaleRevisionError, StaleSessionError
from federation.policy import FlowIntent, PolicyEngine
from federation.sqlite_store import (
    EFFECTIVE_STATES,
    LIVE_STATES,
    ST_ACTIVE,
    ST_EXPIRED,
    ST_OFFERED,
    ST_REMOVED,
    ST_RETIRING,
    TERMINAL_STATES,
    Repo,
    SqliteStore,
)

DEST = RouteRole.DESTINATION.value
SRC = RouteRole.SOURCE.value


@dataclass(frozen=True)
class FlowDecision:
    flow_uid: str
    outcome: str  # granted | pending | denied | removed
    reason: str
    route_revision: Optional[int] = None


@dataclass
class RouteAllocator:
    store: SqliteStore
    policy: PolicyEngine
    boards: BoardVerifier
    clock: MonoClock = field(default_factory=SystemClocks)
    default_lease_s: int = DEFAULT_ENDPOINT_LEASE_S
    max_lease_s: int = MAX_ENDPOINT_LEASE_S
    liveness_s: float = DOMAIN_LIVENESS_S
    intent_ttl_s: float = INTENT_AUTHORITY_TTL_S
    max_poll_latency_s: float = MAX_POLL_LATENCY_S
    upper_margin_s: float = UPPER_BOUND_MARGIN_S
    # Set by the coordinator after each successful FULL reconciler sync.
    last_full_sync_mono: Optional[float] = None

    # ------------------------------------------------------------------ intents
    def intent_authority_remaining(self, now: float) -> int:
        if self.last_full_sync_mono is None:
            return 0
        return max(0, math.floor(self.last_full_sync_mono + self.intent_ttl_s - now))

    def reconcile_flow(self, flow_uid: str) -> FlowDecision:
        now = self.clock.monotonic()
        with self.store.transaction() as tx:
            self._sweep(tx, now)
            decision = self._reconcile_in_tx(tx, flow_uid, now)
            self._sweep(tx, now)
        return decision

    def _reconcile_in_tx(self, tx: Repo, flow_uid: str, now: float) -> FlowDecision:
        irow = tx.intent(flow_uid)
        live = tx.routes_for_flow(flow_uid, LIVE_STATES)

        if irow is None or irow["deleted"] or not irow["enabled"]:
            why = "intent deleted" if (irow is None or irow["deleted"]) else "intent disabled"
            self._retire_rows(tx, live, why, now)
            self._sweep(tx, now)
            if not tx.routes_for_flow(flow_uid, EFFECTIVE_STATES):
                tx.release_slots_of_flow(flow_uid)
                return FlowDecision(flow_uid, "removed", f"{why}; cleanup complete")
            return FlowDecision(flow_uid, "removed", f"{why}; awaiting removal ACK or expiry")

        intent = intent_from_row(irow)

        if self.intent_authority_remaining(now) <= 0:
            # Missing fresh full sync: no new grants; existing leases lapse.
            return FlowDecision(flow_uid, "pending", "intent authority lapsed (no fresh full sync)")

        ok, reason, ctx = self._evaluate(tx, intent, now)
        if not ok:
            self._retire_rows(tx, live, reason, now)
            return FlowDecision(flow_uid, "denied", reason)

        if live:
            rev = max(int(r["route_revision"]) for r in live)
            dest = next((r for r in live if r["role"] == DEST and int(r["route_revision"]) == rev), None)
            src = next((r for r in live if r["role"] == SRC and int(r["route_revision"]) == rev), None)
            stale = [r for r in live if int(r["route_revision"]) != rev]
            if stale:
                self._retire_rows(tx, stale, "superseded revision", now)
            why = self._unhealthy_reason(dest, src, intent, ctx)
            if why is None and src is None and tx.route(flow_uid, rev, SRC) is not None:
                why = "source route of current revision ended"
            if why is None:
                assert dest is not None
                if dest["state"] == ST_ACTIVE and src is None:
                    self._offer_source(tx, dest, ctx, now)
                return FlowDecision(flow_uid, "granted", "healthy binding renewed", rev)
            self._retire_rows(tx, live, why, now)
            self._sweep(tx, now)

        # Fresh revision path. No overlapping effective revisions of the SAME
        # flow either: a retargeted flow (new slot) must still wait until the
        # previous revision is removal-ACKed or past its upper-bound expiry,
        # otherwise the source could briefly forward under two revisions.
        if tx.routes_for_flow(flow_uid, EFFECTIVE_STATES):
            return FlowDecision(flow_uid, "pending", "waiting for previous revision removal/expiry")
        occupying = tx.effective_routes_on_slot(intent.destination_domain, intent.destination_target)
        if occupying:
            others = {r["flow_uid"] for r in occupying if r["flow_uid"] != flow_uid}
            if others:
                return FlowDecision(flow_uid, "denied", "destination slot occupied by another flow")
            return FlowDecision(flow_uid, "pending", "waiting for previous revision removal/expiry")
        slot = tx.slot(intent.destination_domain, intent.destination_target)
        if slot is not None and slot["flow_uid"] != flow_uid:
            owner = tx.intent(slot["flow_uid"])
            if owner is not None and not owner["deleted"] and owner["enabled"]:
                return FlowDecision(flow_uid, "denied", "destination slot reserved by another flow")
            tx.release_slots_of_flow(slot["flow_uid"])

        new_rev = tx.max_revision(flow_uid) + 1
        tx.claim_slot(intent.destination_domain, intent.destination_target, flow_uid, new_rev, now)
        tx.insert_route(self._route_row(intent, new_rev, DEST, intent.destination_domain,
                                        ctx["dest_session"], ctx["admitted_json"], now))
        self._note_max_lease(tx)
        return FlowDecision(flow_uid, "granted", "destination offered (new revision)", new_rev)

    def _evaluate(self, tx: Repo, intent: FlowIntent, now: float) -> tuple[bool, str, dict[str, Any]]:
        ctx: dict[str, Any] = {}
        src_sess = self._live_session(tx, intent.source_domain, now)
        dst_sess = self._live_session(tx, intent.destination_domain, now)
        inventory = [inventory_item(r) for r in tx.domain_inventory(intent.source_domain)]
        dest_inventory = [inventory_item(r) for r in tx.domain_inventory(intent.destination_domain)]
        try:
            self.policy.evaluate(intent, source_inventory=inventory, destination_inventory=dest_inventory,
                                 destination_alive=dst_sess is not None,
                                 source_alive=src_sess is not None)
        except PolicyDeniedError as exc:
            return False, str(exc), ctx
        assert src_sess is not None and dst_sess is not None
        key = ResourceKey(intent.source_domain, intent.source_resource)
        mapping = mapping_from_row(key, tx.board_mapping(*key.as_tuple()))
        try:
            admitted = self.boards.eligible(key, mapping)
        except BoardIneligibleError as exc:
            return False, f"board ineligible: {exc}", ctx
        ctx.update(
            src_session=src_sess["session_id"],
            dest_session=dst_sess["session_id"],
            admitted=admitted,
            admitted_json=None if admitted is None else json.dumps(admitted.to_admitted_json(), sort_keys=True),
        )
        return True, "eligible", ctx

    def _unhealthy_reason(self, dest: Optional[sqlite3.Row], src: Optional[sqlite3.Row],
                          intent: FlowIntent, ctx: dict[str, Any]) -> Optional[str]:
        if dest is None:
            return "destination route missing for current revision"
        if not same_binding(dest, intent):
            return "binding or generation changed"
        if dest["session_id"] != ctx["dest_session"]:
            return "destination session replaced"
        if src is not None and src["session_id"] != ctx["src_session"]:
            return "source session replaced"
        if (dest["admitted_json"] or None) != ctx["admitted_json"]:
            return "admitted board tuple/epoch changed"
        return None

    # --------------------------------------------------------------------- poll
    def serve_poll(self, domain_id: str, session_id: str) -> tuple[list[RouteAssignment], list[RouteRemoval]]:
        """Build an authoritative reply; persist every grant before returning."""
        now = self.clock.monotonic()
        assignments: list[RouteAssignment] = []
        removals: list[RouteRemoval] = []
        with self.store.transaction() as tx:
            tx.touch_session(session_id, now)
            self._sweep(tx, now)
            for r in tx.routes_for_domain(domain_id, (ST_RETIRING,)):
                removals.append(RouteRemoval(
                    flow_uid=r["flow_uid"], route_revision=int(r["route_revision"]),
                    role=RouteRole(r["role"]), domain_id=r["domain_id"],
                    destination_target=r["destination_target"],
                    source_resource=r["source_resource"], reason=r["retire_reason"] or "",
                ))
            for r in tx.routes_for_domain(domain_id, LIVE_STATES):
                if r["session_id"] != session_id:
                    continue
                lease = self._grant_lease(tx, r, now)
                if lease < 1:
                    continue
                seq = tx.record_offer(r, lease, now, self.upper_margin_s)
                if r["state"] == ST_ACTIVE:
                    # Spec §8.2/§9: one install ACK per revision; a same-revision renewal
                    # extends the endpoint's lease without a new ACK. The coordinator's
                    # estimate of the endpoint deadline (used to cap the SOURCE grant) is
                    # served time minus the RPC timeout plus the lease (§9.3 allows this
                    # conservative estimate; both endpoints enforce their own deadlines).
                    tx.confirm_lower_deadline(r["flow_uid"], int(r["route_revision"]), r["role"],
                                              now - self.max_poll_latency_s + lease)
                admitted = json.loads(r["admitted_json"] or "null") or {}
                assignments.append(RouteAssignment(
                    flow_uid=r["flow_uid"], flow_generation=int(r["flow_generation"]),
                    route_revision=int(r["route_revision"]), role=RouteRole(r["role"]),
                    domain_id=r["domain_id"], source_domain=r["source_domain"],
                    source_resource=r["source_resource"], destination_domain=r["destination_domain"],
                    destination_target=r["destination_target"], schema=r["schema"],
                    lease_seconds=lease, session_id=r["session_id"], offer_seq=seq,
                    admitted_provider_scope=admitted.get("provider_scope"),
                    admitted_managed_uid=admitted.get("managed_uid"),
                    admitted_external_board_id=admitted.get("external_board_id"),
                ))
        return assignments, removals

    def _grant_lease(self, tx: Repo, r: sqlite3.Row, now: float) -> int:
        caps = [self.default_lease_s, self.max_lease_s, self.intent_authority_remaining(now)]
        irow = tx.intent(r["flow_uid"])
        if irow is None or irow["deleted"] or not irow["enabled"] or int(irow["generation"]) != int(r["flow_generation"]):
            return 0
        if self.boards.integrated:
            key = ResourceKey(r["source_domain"], r["source_resource"])
            mapping = mapping_from_row(key, tx.board_mapping(*key.as_tuple()))
            admitted = json.loads(r["admitted_json"] or "null")
            if mapping is None or admitted is None:
                return 0
            caps.append(self.boards.remaining_grant_seconds(key, mapping, expected_epoch=int(admitted.get("epoch", -1))))
        if r["role"] == SRC:
            dest = tx.route(r["flow_uid"], int(r["route_revision"]), DEST)
            if dest is None or dest["state"] != ST_ACTIVE or dest["confirmed_lower_deadline_mono"] is None:
                return 0
            caps.append(math.floor(float(dest["confirmed_lower_deadline_mono"]) - now))
        return max(0, int(min(caps)))

    # ---------------------------------------------------------------------- ack
    def apply_ack(self, ack: RouteAck) -> None:
        """Fence domain/session/revision; no stale ACK replay. ``offer_seq`` is optional
        (internal callers): without it the ACK binds to the latest offer of this route to
        this session (spec ACK = exact UID/revision/session)."""
        now = self.clock.monotonic()
        with self.store.transaction() as tx:
            self._sweep(tx, now)
            r = tx.route(ack.flow_uid, ack.route_revision, ack.role.value)
            active = tx.active_session(ack.domain_id)
            if active is None or active["session_id"] != ack.session_id:
                raise StaleSessionError("ACK session is not the domain's active session")
            if r is None:
                raise StaleRevisionError("ACK for unknown route revision")
            if r["domain_id"] != ack.domain_id:
                raise StaleRevisionError("ACK domain mismatch")

            if ack.kind is AckKind.REMOVAL:
                if r["state"] in TERMINAL_STATES:
                    return  # idempotent
                tx.set_route_state(ack.flow_uid, ack.route_revision, ack.role.value, ST_REMOVED, now,
                                   "removal ACKed")
                tx.record_ack(ack.flow_uid, ack.route_revision, ack.role.value, ack.kind.value,
                              ack.domain_id, ack.session_id, ack.offer_seq, now)
                if ack.role is RouteRole.DESTINATION:
                    src = tx.route(ack.flow_uid, ack.route_revision, SRC)
                    if src is not None and src["state"] in LIVE_STATES:
                        self._retire_rows(tx, [src], "destination removed", now)
                return

            # INSTALL
            if r["session_id"] != ack.session_id:
                raise StaleRevisionError("install ACK from a session the route was not offered to")
            if r["state"] not in LIVE_STATES:
                raise StaleRevisionError(f"install ACK for {r['state']} revision rejected")
            if ack.result != "ok":
                # The endpoint could not install (e.g. slot_conflict): withdraw this revision.
                # A failed destination also withdraws its source (sweep).
                self._retire_rows(tx, [r], f"install failed: {ack.result}", now)
                tx.record_ack(ack.flow_uid, ack.route_revision, ack.role.value, ack.kind.value,
                              ack.domain_id, ack.session_id, ack.offer_seq, now)
                self._sweep(tx, now)
                return
            if ack.offer_seq is None:
                offer = tx.latest_offer(ack.flow_uid, ack.route_revision, ack.role.value, ack.session_id)
            else:
                offer = tx.offer(int(ack.offer_seq))
            if offer is None or (offer["flow_uid"], int(offer["route_revision"]), offer["role"], offer["session_id"]) != (
                ack.flow_uid, ack.route_revision, ack.role.value, ack.session_id
            ):
                raise StaleRevisionError("install ACK does not match a served offer of this route/session")
            if ack.role is RouteRole.SOURCE:
                dest = tx.route(ack.flow_uid, ack.route_revision, DEST)
                if dest is None or dest["state"] != ST_ACTIVE:
                    raise StaleRevisionError("source install ACK before destination install ACK denied")
            lower = float(offer["served_mono"]) - self.max_poll_latency_s + int(offer["lease_s"])
            tx.confirm_lower_deadline(ack.flow_uid, ack.route_revision, ack.role.value, lower)
            tx.record_ack(ack.flow_uid, ack.route_revision, ack.role.value, ack.kind.value,
                          ack.domain_id, ack.session_id, ack.offer_seq, now)
            if r["state"] == ST_OFFERED:
                tx.set_route_state(ack.flow_uid, ack.route_revision, ack.role.value, ST_ACTIVE, now)
            if ack.role is RouteRole.DESTINATION and tx.route(ack.flow_uid, ack.route_revision, SRC) is None:
                irow = tx.intent(ack.flow_uid)
                if irow is not None and not irow["deleted"] and irow["enabled"]:
                    intent = intent_from_row(irow)
                    ok, _reason, ctx = self._evaluate(tx, intent, now)
                    dest_row = tx.route(ack.flow_uid, ack.route_revision, DEST)
                    if ok and dest_row is not None and self._unhealthy_reason(dest_row, None, intent, ctx) is None:
                        self._offer_source(tx, dest_row, ctx, now)

    # ------------------------------------------------------------- lifecycle ops
    def retire_flow(self, flow_uid: str, reason: str) -> None:
        now = self.clock.monotonic()
        with self.store.transaction() as tx:
            self._retire_rows(tx, tx.routes_for_flow(flow_uid, LIVE_STATES), reason, now)
            self._sweep(tx, now)

    def sweep(self) -> None:
        now = self.clock.monotonic()
        with self.store.transaction() as tx:
            self._sweep(tx, now)

    def restart_recovery(self) -> int:
        """Coordinator (re)start: discard grants and sessions conservatively."""
        now = self.clock.monotonic()
        with self.store.transaction() as tx:
            tx.deactivate_all_sessions()
            issued = int(tx.get_meta("max_lease_s_issued") or self.max_lease_s)
            bound = now + max(issued, self.max_lease_s) + self.upper_margin_s
            rows = tx.routes_in_states(EFFECTIVE_STATES)
            for r in rows:
                key = (r["flow_uid"], int(r["route_revision"]), r["role"])
                if r["last_offer_mono"] is None:
                    tx.set_route_state(*key, ST_EXPIRED, now, "coordinator restart (never served)")
                    continue
                if r["state"] != ST_RETIRING:
                    tx.set_route_state(*key, ST_RETIRING, now, "coordinator restart")
                tx.set_upper_expiry(*key, bound)
            return len(rows)

    # ---------------------------------------------------------------- internals
    def _sweep(self, tx: Repo, now: float) -> None:
        for r in tx.routes_in_states(EFFECTIVE_STATES):
            key = (r["flow_uid"], int(r["route_revision"]), r["role"])
            upper = r["upper_expiry_mono"]
            if r["state"] == ST_RETIRING:
                if upper is None or now > float(upper):
                    tx.set_route_state(*key, ST_EXPIRED, now, None)
            elif upper is not None and now > float(upper):
                tx.set_route_state(*key, ST_EXPIRED, now, "lease lapsed without renewal")
        # A source must not outlive its destination revision.
        for r in tx.routes_in_states(LIVE_STATES):
            if r["role"] != SRC:
                continue
            dest = tx.route(r["flow_uid"], int(r["route_revision"]), DEST)
            if dest is None or dest["state"] not in LIVE_STATES:
                self._retire_rows(tx, [r], "destination no longer live", now)
        tx.prune_offers(now - 10 * self.max_lease_s)

    def _retire_rows(self, tx: Repo, rows: list[sqlite3.Row], reason: str, now: float) -> None:
        # Source before destination so the producer stops first.
        for r in sorted(rows, key=lambda x: 0 if x["role"] == SRC else 1):
            cur = tx.route(r["flow_uid"], int(r["route_revision"]), r["role"])
            if cur is not None and cur["state"] in LIVE_STATES:
                tx.set_route_state(r["flow_uid"], int(r["route_revision"]), r["role"], ST_RETIRING, now, reason)

    def _offer_source(self, tx: Repo, dest: sqlite3.Row, ctx: dict[str, Any], now: float) -> None:
        intent = FlowIntent(
            flow_uid=dest["flow_uid"], generation=int(dest["flow_generation"]),
            source_domain=dest["source_domain"], source_resource=dest["source_resource"],
            destination_domain=dest["destination_domain"], destination_target=dest["destination_target"],
            schema=dest["schema"],
        )
        tx.insert_route(self._route_row(intent, int(dest["route_revision"]), SRC, dest["source_domain"],
                                        ctx["src_session"], dest["admitted_json"], now))

    def _route_row(self, intent: FlowIntent, rev: int, role: str, domain: str, session: str,
                   admitted_json: Optional[str], now: float) -> dict[str, Any]:
        return {
            "flow_uid": intent.flow_uid, "route_revision": rev, "flow_generation": intent.generation,
            "role": role, "domain_id": domain, "source_domain": intent.source_domain,
            "source_resource": intent.source_resource, "destination_domain": intent.destination_domain,
            "destination_target": intent.destination_target, "schema": intent.schema,
            "lease_seconds": min(self.default_lease_s, self.max_lease_s), "session_id": session,
            "state": ST_OFFERED, "admitted_json": admitted_json, "created_mono": now,
        }

    def _note_max_lease(self, tx: Repo) -> None:
        issued = int(tx.get_meta("max_lease_s_issued") or 0)
        if self.max_lease_s > issued:
            tx.set_meta("max_lease_s_issued", str(self.max_lease_s))

    def _live_session(self, tx: Repo, domain_id: str, now: float) -> Optional[sqlite3.Row]:
        s = tx.active_session(domain_id)
        if s is None:
            return None
        seen = s["last_seen_mono"]
        if seen is None or now - float(seen) > self.liveness_s:
            return None
        return s


# ------------------------------------------------------------------- helpers
def intent_from_row(irow: sqlite3.Row) -> FlowIntent:
    spec = json.loads(irow["spec_json"])
    return FlowIntent(
        flow_uid=irow["flow_uid"], generation=int(irow["generation"]),
        source_domain=spec["source_domain"], source_resource=spec["source_resource"],
        destination_domain=spec["destination_domain"], destination_target=spec["destination_target"],
        schema=spec["schema"], enabled=bool(irow["enabled"]),
    )


def inventory_item(raw: dict[str, Any]) -> InventoryResource:
    return InventoryResource(
        domain_id=raw["domain_id"], resource_id=raw["resource_id"], kind=raw.get("kind", "sensor"),
        exportable=raw.get("exportable") is True, metadata=raw.get("metadata") or {},
    )


def mapping_from_row(key: ResourceKey, row: Optional[sqlite3.Row]) -> Optional[BoardMapping]:
    if row is None:
        return None
    return BoardMapping(resource_key=key, provider_scope=row["provider_scope"],
                        managed_uid=row["managed_uid"], external_board_id=row["external_board_id"])


def same_binding(row: sqlite3.Row, intent: FlowIntent) -> bool:
    return (
        row["source_domain"] == intent.source_domain
        and row["source_resource"] == intent.source_resource
        and row["destination_domain"] == intent.destination_domain
        and row["destination_target"] == intent.destination_target
        and row["schema"] == intent.schema
        and int(row["flow_generation"]) == intent.generation
    )
