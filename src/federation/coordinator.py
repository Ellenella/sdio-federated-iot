"""Management coordinator: registry, discovery, poll, ACK, intent sync, status.

- Caller identity (domain, session) comes ONLY from the authenticated
  ``SessionInfo`` built by the WAMP layer from router context; payload
  domain/session claims are cross-checked and never trusted.
- Authoritative poll: errors are returned as non-OK outcomes, never as an
  empty OK.
- The reconciler submits FULL desired snapshots via ``sync_intents``; it
  never touches SQLite. A successful full sync (re)establishes intent
  authority; missing syncs eventually stop renewals.
- Board mappings are operator-owned: only the ``operator`` role (Unix service
  socket only) may change them, via ``operator_*`` methods; the mapped identity
  is resolved from the allowlisted Crossplane Device, never taken from the caller.
- Provider calls happen only in ``tick()`` (BoardVerifier.refresh), never
  in poll/ACK/snapshot paths and never per MQTT observation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from federation.board_verifier import BoardVerifier
from federation.clocks import MonoClock, SystemClocks
from federation.contracts import (
    PROC_ACK_ROUTE,
    PROC_DISCOVER,
    PROC_FLOW_STATUS,
    PROC_OP_BOARD_STATUS,
    PROC_OP_LIST_BOARD_MAPPINGS,
    PROC_OP_REMOVE_BOARD_MAPPING,
    PROC_OP_SET_BOARD_MAPPING,
    PROC_POLL_ASSIGNMENTS,
    PROC_REGISTER,
    PROC_SYNC_INTENTS,
    AckKind,
    PollOutcomeKind,
    PollResult,
    ResourceKey,
    RouteAck,
    RouteRole,
    OBSERVATION_SCHEMA,
    RunProfile,
    SessionInfo,
    require_ident,
)
from federation.errors import (
    AuthorizationError,
    BoardMappingRejectedError,
    FailClosedError,
    NotAuthoritativeError,
    StaleFenceError,
    StoreConflictError,
)
from federation.policy import FlowIntent, PolicyEngine
from federation.route_allocator import (
    FlowDecision,
    RouteAllocator,
    inventory_item,
    mapping_from_row,
)
from federation.sqlite_store import EFFECTIVE_STATES, LIVE_STATES, ST_ACTIVE, SqliteStore
from federation.wamp_authz import WampAuthorizer

MAX_INVENTORY_ITEMS = 256
MAX_METADATA_BYTES = 2048
# Destination report counts as fresh data if its last valid sample is at most this old
# (spec §9.4 consumer reception timeout), advanced by time since the report arrived.
DATA_FRESH_MAX_AGE_S = 5.0


@dataclass
class Coordinator:
    store: SqliteStore
    policy: PolicyEngine
    boards: BoardVerifier
    allocator: RouteAllocator
    authz: WampAuthorizer = field(default_factory=WampAuthorizer)
    clock: MonoClock = field(default_factory=SystemClocks)
    # Test/degraded switch: poll returns ERROR (never empty OK).
    poll_degraded: bool = False
    _decisions: dict[str, FlowDecision] = field(default_factory=dict)
    _sync_epoch: Optional[str] = None
    _sync_seq: int = -1
    # Latest poll health per domain (spec §8.2): (received_mono, sensor_health, route_health).
    # Cooperative evidence for status/discovery only; never grants authority.
    _health: dict[str, tuple[float, tuple, tuple]] = field(default_factory=dict)

    @classmethod
    def create(cls, store: SqliteStore, *, profile: RunProfile = RunProfile.ISOLATED,
               boards: Optional[BoardVerifier] = None, clock: Optional[MonoClock] = None,
               policy: Optional[PolicyEngine] = None, **allocator_kwargs: Any) -> "Coordinator":
        clock = clock or SystemClocks()
        boards = boards or BoardVerifier(profile=profile, clock=clock)
        if boards.profile is not profile:
            raise FailClosedError(f"profile mismatch: coordinator={profile.value} boards={boards.profile.value}")
        policy = policy or PolicyEngine()
        allocator = RouteAllocator(store=store, policy=policy, boards=boards, clock=clock, **allocator_kwargs)
        return cls(store=store, policy=policy, boards=boards, allocator=allocator, clock=clock)

    # ------------------------------------------------------------- lifecycle
    def start(self) -> int:
        """Restart semantics: drop live proof, sessions and grants; require
        fresh proof, registration, full intent sync and new revisions."""
        self.boards.clear_live_proof()
        self.allocator.last_full_sync_mono = None
        self._sync_epoch, self._sync_seq = None, -1
        return self.allocator.restart_recovery()

    def tick(self) -> list[FlowDecision]:
        """Periodic management step (e.g. every 1 s), off the MQTT path."""
        if self.boards.integrated:
            with self.store.read() as r:
                mappings = r.board_mappings()
            for m in mappings:
                key = ResourceKey(m["domain_id"], m["resource_id"])
                self.boards.refresh(key, mapping_from_row(key, m))
        return self.reconcile_all()

    def reconcile_all(self) -> list[FlowDecision]:
        with self.store.read() as r:
            uids = [row["flow_uid"] for row in r.intents(include_deleted=True)]
        out = []
        for uid in uids:
            d = self.allocator.reconcile_flow(uid)
            self._decisions[uid] = d
            out.append(d)
        self.allocator.sweep()
        return out

    # ------------------------------------------------------------ agent RPCs
    def register(self, caller: SessionInfo, inventory: list[Mapping[str, Any]]) -> dict[str, Any]:
        self.authz.require_call(caller, PROC_REGISTER, claimed_domain=caller.domain_id)
        if not isinstance(inventory, list) or len(inventory) > MAX_INVENTORY_ITEMS:
            raise AuthorizationError("inventory must be a bounded list")
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in inventory:
            if not isinstance(item, Mapping):
                raise AuthorizationError("inventory item must be an object")
            if str(item.get("domain_id", caller.domain_id)) != caller.domain_id:
                raise AuthorizationError("inventory domain must match authenticated domain")
            rid = require_ident(item.get("resource_id"), "resource_id")
            if rid in seen:
                raise AuthorizationError(f"duplicate resource_id {rid}")
            seen.add(rid)
            meta = dict(item.get("metadata") or {})
            if len(json.dumps(meta, sort_keys=True)) > MAX_METADATA_BYTES:
                raise AuthorizationError("inventory metadata too large")
            normalized.append({
                "domain_id": caller.domain_id,
                "resource_id": rid,
                "kind": str(item.get("kind", "sensor"))[:32],
                # Default deny: only an explicit boolean true exports.
                "exportable": item.get("exportable") is True,
                "metadata": meta,
            })
        now = self.clock.monotonic()
        with self.store.transaction() as tx:
            existing = tx.session_row(caller.session_id)
            if existing is not None and existing["domain_id"] != caller.domain_id:
                raise AuthorizationError("session id already bound to another domain")
            # Replaced by a newer session => stale. Deactivated by coordinator
            # restart (replaced_by NULL) => fresh registration is allowed.
            if existing is not None and not existing["active"] and existing["replaced_by"] is not None:
                raise StaleFenceError("session was replaced; reconnect with a new session")
            tx.upsert_domain(caller.domain_id, caller.authid, caller.session_id, normalized, now)
            replaced = tx.replace_active_session(caller.domain_id, caller.authid, caller.authrole,
                                                 caller.session_id, now)
        # Routes bound to replaced sessions are invalid; retire + re-plan now.
        if replaced:
            self.reconcile_all()
        return {"ok": True, "domain_id": caller.domain_id, "session_id": caller.session_id,
                "inventory_count": len(normalized), "replaced_sessions": len(replaced)}

    def poll_assignments(self, caller: SessionInfo) -> PollResult:
        """Authoritative poll. Degradation yields ERROR/NOT_REGISTERED, never empty OK."""
        self.authz.require_call(caller, PROC_POLL_ASSIGNMENTS, claimed_domain=caller.domain_id)
        started = self.clock.monotonic()
        if self.poll_degraded:
            return PollResult(PollOutcomeKind.ERROR, poll_started_mono=started,
                              detail="coordinator poll degraded; not authoritative empty")
        try:
            with self.store.read() as r:
                active = r.active_session(caller.domain_id)
            if active is None or active["session_id"] != caller.session_id:
                return PollResult(PollOutcomeKind.NOT_REGISTERED, poll_started_mono=started,
                                  detail="session not registered/active; register, then poll")
            assignments, removals = self.allocator.serve_poll(caller.domain_id, caller.session_id)
            return PollResult(PollOutcomeKind.OK, tuple(assignments), tuple(removals), started)
        except FailClosedError as exc:
            return PollResult(PollOutcomeKind.ERROR, poll_started_mono=started, detail=f"fail-closed: {exc}")

    def record_health(self, caller: SessionInfo, sensor_health: tuple, route_health: tuple) -> None:
        """Keep the latest health report of the caller's CURRENT session only."""
        with self.store.read() as r:
            active = r.active_session(caller.domain_id)
        if active is not None and active["session_id"] == caller.session_id:
            self._health[caller.domain_id] = (self.clock.monotonic(), tuple(sensor_health), tuple(route_health))

    def _sensor_fresh(self, domain_id: str, resource_id: str) -> Optional[bool]:
        h = self._health.get(domain_id)
        if h is None:
            return None
        for s in h[1]:
            if s.get("resource_id") == resource_id:
                return bool(s.get("fresh")) and s.get("export") is True
        return None

    def _data_fresh(self, flow_uid: str, revision: Optional[int], dest_domain: Optional[str]) -> bool:
        if revision is None or dest_domain is None:
            return False
        h = self._health.get(dest_domain)
        if h is None:
            return False
        elapsed = self.clock.monotonic() - h[0]
        for rh in h[2]:
            if rh.get("uid") == flow_uid and rh.get("revision") == revision and rh.get("role") == "destination":
                age_ms = rh.get("last_valid_sample_age_ms")
                return (age_ms is not None and int(rh.get("accepted_count") or 0) > 0
                        and age_ms / 1000.0 + elapsed <= DATA_FRESH_MAX_AGE_S)
        return False

    def discover_resources(self, caller: SessionInfo, source_domain: str, capability: str,
                           schema: str) -> list[tuple[str, str, bool]]:
        """Spec §8.1 discovery: (domain, resource, available) of authorized, compatible
        resources of ``source_domain``. ``available`` = source domain live AND its last
        sensor report fresh (liveness and freshness are distinct). Denied or incompatible
        resources are simply absent; no host details are disclosed."""
        self.authz.require_call(caller, PROC_DISCOVER, claimed_domain=caller.domain_id)
        if source_domain == caller.domain_id:
            return []
        now = self.clock.monotonic()
        out: list[tuple[str, str, bool]] = []
        with self.store.read() as r:
            sess = r.active_session(source_domain)
            live = (sess is not None and sess["last_seen_mono"] is not None
                    and now - float(sess["last_seen_mono"]) <= self.allocator.liveness_s)
            for raw in r.domain_inventory(source_domain):
                meta = raw.get("metadata") or {}
                if raw.get("kind") != "sensor" or meta.get("capability") != capability or meta.get("schema") != schema:
                    continue
                key = ResourceKey(source_domain, raw["resource_id"])
                board_ok = True
                if self.boards.integrated:
                    try:
                        self.boards.eligible(key, mapping_from_row(key, r.board_mapping(*key.as_tuple())))
                    except Exception:  # noqa: BLE001
                        board_ok = False
                if self.policy.may_disclose(resource=key, inventory=[inventory_item(raw)],
                                            board_eligible=board_ok, integrated=self.boards.integrated):
                    fresh = self._sensor_fresh(source_domain, raw["resource_id"])
                    out.append((source_domain, raw["resource_id"], bool(live and fresh is not False)))
        return out

    @staticmethod
    def require_authoritative_poll(result: PollResult) -> list:
        if not result.is_authoritative:
            raise NotAuthoritativeError(f"poll outcome={result.outcome.value}: {result.detail}")
        return list(result.assignments)

    def ack_route(self, caller: SessionInfo, payload: Mapping[str, Any]) -> dict[str, Any]:
        self.authz.require_call(caller, PROC_ACK_ROUTE, claimed_domain=caller.domain_id)
        if str(payload.get("domain_id", caller.domain_id)) != caller.domain_id:
            raise AuthorizationError("ACK domain claim mismatch")
        if str(payload.get("session_id", caller.session_id)) != caller.session_id:
            raise AuthorizationError("ACK session claim mismatch")
        seq = payload.get("offer_seq")
        ack = RouteAck(
            flow_uid=str(payload["flow_uid"]),
            route_revision=int(payload["route_revision"]),
            role=RouteRole(payload["role"]),
            kind=AckKind(payload["kind"]),
            domain_id=caller.domain_id,
            session_id=caller.session_id,
            offer_seq=None if seq is None else int(seq),
            result=str(payload.get("result", "ok")),
            reason=payload.get("reason"),
        )
        self.allocator.apply_ack(ack)
        return {"ok": True}

    def discover(self, caller: SessionInfo) -> dict[str, Any]:
        """Disclose exportable resources of OTHER domains; integrated requires
        current board eligibility (cache only, no provider call)."""
        self.authz.require_call(caller, PROC_DISCOVER, claimed_domain=caller.domain_id)
        resources: list[dict[str, Any]] = []
        with self.store.read() as r:
            for d in r.list_domains():
                domain_id = d["domain_id"]
                if domain_id == caller.domain_id:
                    continue
                for raw in r.domain_inventory(domain_id):
                    key = ResourceKey(domain_id, raw["resource_id"])
                    board_ok = True
                    if self.boards.integrated:
                        try:
                            self.boards.eligible(key, mapping_from_row(key, r.board_mapping(*key.as_tuple())))
                        except Exception:  # noqa: BLE001
                            board_ok = False
                    if self.policy.may_disclose(resource=key, inventory=[inventory_item(raw)],
                                                board_eligible=board_ok, integrated=self.boards.integrated):
                        resources.append({"domain_id": domain_id, "resource_id": raw["resource_id"],
                                          "kind": raw.get("kind", "sensor")})
        return {"resources": resources}

    # ------------------------------------------------------- reconciler RPCs
    def sync_intents(self, caller: SessionInfo, request: Mapping[str, Any]) -> dict[str, Any]:
        """Full desired-state snapshot from the single reconciler.

        request = {"epoch": str, "seq": int, "full": true, "intents": [...]}
        Each intent: flow_uid, generation, source_domain, source_resource,
        destination_domain, destination_target, schema, enabled, deleting.
        A stale/duplicate (epoch, seq) is rejected so it cannot renew
        obsolete intent.
        """
        self.authz.require_call(caller, PROC_SYNC_INTENTS)
        epoch = str(request.get("epoch", ""))
        seq = int(request.get("seq", -1))
        if not epoch or seq < 0 or request.get("full") is not True:
            raise AuthorizationError("sync must be a full snapshot with epoch and seq")
        if epoch == self._sync_epoch and seq <= self._sync_seq:
            raise StaleFenceError(f"stale or duplicate sync seq {seq} <= {self._sync_seq}")
        intents = [self._parse_intent(i) for i in request.get("intents") or []]
        now = self.clock.monotonic()
        live_uids = {i.flow_uid for i, deleting in intents if not deleting}
        with self.store.transaction() as tx:
            for intent, deleting in intents:
                if deleting:
                    tx.mark_intent_deleted(intent.flow_uid, now)
                    continue
                tx.upsert_intent(intent.flow_uid, intent.generation, {
                    "source_domain": intent.source_domain, "source_resource": intent.source_resource,
                    "destination_domain": intent.destination_domain,
                    "destination_target": intent.destination_target, "schema": intent.schema,
                }, intent.enabled, now)
            for row in tx.intents():
                if row["flow_uid"] not in live_uids:
                    tx.mark_intent_deleted(row["flow_uid"], now)
        self._sync_epoch, self._sync_seq = epoch, seq
        self.allocator.last_full_sync_mono = now
        self.reconcile_all()
        return {"ok": True, "statuses": {i.flow_uid: self.flow_status_for(i.flow_uid) for i, _ in intents}}

    def flow_status(self, caller: SessionInfo, flow_uid: str) -> dict[str, Any]:
        self.authz.require_call(caller, PROC_FLOW_STATUS)
        return self.flow_status_for(flow_uid)

    def flow_status_for(self, flow_uid: str) -> dict[str, Any]:
        with self.store.read() as r:
            irow = r.intent(flow_uid)
            effective = r.routes_for_flow(flow_uid, EFFECTIVE_STATES)
            live = [x for x in effective if x["state"] in LIVE_STATES]
        rev = max((int(x["route_revision"]) for x in live), default=None)
        dest_domain = None if irow is None else json.loads(irow["spec_json"]).get("destination_domain")
        dest_active = any(x["role"] == "destination" and x["state"] == ST_ACTIVE and int(x["route_revision"]) == rev for x in live)
        src_active = any(x["role"] == "source" and x["state"] == ST_ACTIVE and int(x["route_revision"]) == rev for x in live)
        decision = self._decisions.get(flow_uid)
        withdrawn = irow is None or bool(irow["deleted"]) or not bool(irow["enabled"])
        return {
            "flow_uid": flow_uid,
            "known": irow is not None,
            "generation": None if irow is None else int(irow["generation"]),
            "route_revision": rev,
            "destination_active": dest_active,
            "source_active": src_active,
            # configured: both endpoints ACKed the current revision. dataFresh
            # is edge evidence (accepted samples) and is NOT derived here.
            "configured": dest_active and src_active,
            # Edge evidence: the destination reported accepted samples for this revision.
            "data_fresh": dest_active and src_active and self._data_fresh(flow_uid, rev, dest_domain),
            "cleanup_complete": withdrawn and not effective,
            "effective_routes": len(effective),
            "decision": None if decision is None else decision.outcome,
            "reason": "" if decision is None else decision.reason,
        }

    # ------------------------------------------------------ operator API
    def set_board_mapping(self, domain_id: str, resource_id: str, provider_scope: str,
                          managed_uid: str, external_board_id: str) -> None:
        """Operator-owned mapping write (never from inventory/IOFlow/agents)."""
        require_ident(domain_id, "domain_id")
        require_ident(resource_id, "resource_id")
        for v, what in ((provider_scope, "provider_scope"), (managed_uid, "managed_uid"),
                        (external_board_id, "external_board_id")):
            if not isinstance(v, str) or not v or len(v) > 128:
                raise ValueError(f"invalid {what}")
        key = ResourceKey(domain_id, resource_id)
        with self.store.transaction() as tx:
            old = tx.board_mapping(domain_id, resource_id)
            tx.upsert_board_mapping({"domain_id": domain_id, "resource_id": resource_id,
                                     "provider_scope": provider_scope, "managed_uid": managed_uid,
                                     "external_board_id": external_board_id})
        if old is not None and (old["provider_scope"], old["managed_uid"], old["external_board_id"]) != (
            provider_scope, managed_uid, external_board_id
        ):
            # Association change retires routes even without generation change.
            self.boards.invalidate(key, "mapping changed")
        self.reconcile_all()

    def remove_board_mapping(self, domain_id: str, resource_id: str) -> None:
        with self.store.transaction() as tx:
            tx.delete_board_mapping(domain_id, resource_id)
        self.boards.invalidate(ResourceKey(domain_id, resource_id), "mapping removed")
        self.reconcile_all()

    # ------------------------------------------------------ operator RPCs
    @staticmethod
    def _mapping_json(row: Any) -> dict[str, Any]:
        return {k: row[k] for k in ("domain_id", "resource_id", "provider_scope", "managed_uid", "external_board_id")}

    def operator_set_board_mapping(self, caller: SessionInfo, domain_id: str, resource_id: str,
                                   resolved: tuple[str, str, str]) -> dict[str, Any]:
        """``resolved`` = (provider_scope, managed_uid, external_board_id) produced by the
        mapping authority from the Device itself (never from the RPC payload)."""
        self.authz.require_call(caller, PROC_OP_SET_BOARD_MAPPING)
        require_ident(domain_id, "domain_id")
        require_ident(resource_id, "resource_id")
        scope, uid, board = resolved
        with self.store.read() as r:
            for m in r.board_mappings():
                other = (m["domain_id"], m["resource_id"]) != (domain_id, resource_id)
                if other and m["provider_scope"] == scope and (m["external_board_id"] == board or m["managed_uid"] == uid):
                    raise BoardMappingRejectedError(
                        f"board already mapped to {m['domain_id']}/{m['resource_id']}")
        self.set_board_mapping(domain_id, resource_id, scope, uid, board)
        with self.store.read() as r:
            return {"ok": True, "mapping": self._mapping_json(r.board_mapping(domain_id, resource_id))}

    def operator_remove_board_mapping(self, caller: SessionInfo, domain_id: str, resource_id: str) -> dict[str, Any]:
        self.authz.require_call(caller, PROC_OP_REMOVE_BOARD_MAPPING)
        require_ident(domain_id, "domain_id")
        require_ident(resource_id, "resource_id")
        with self.store.read() as r:
            existed = r.board_mapping(domain_id, resource_id) is not None
        self.remove_board_mapping(domain_id, resource_id)
        return {"ok": True, "removed": existed}

    def operator_list_board_mappings(self, caller: SessionInfo) -> dict[str, Any]:
        self.authz.require_call(caller, PROC_OP_LIST_BOARD_MAPPINGS)
        with self.store.read() as r:
            return {"profile": self.boards.profile.value,
                    "mappings": [self._mapping_json(m) for m in r.board_mappings()]}

    def operator_board_status(self, caller: SessionInfo, domain_id: str, resource_id: str) -> dict[str, Any]:
        """Provisioning, operational and flow state for one mapped resource. Cache
        only: never calls the provider/IoTronic. Unmapped resources are rejected."""
        self.authz.require_call(caller, PROC_OP_BOARD_STATUS)
        require_ident(domain_id, "domain_id")
        require_ident(resource_id, "resource_id")
        key = ResourceKey(domain_id, resource_id)
        with self.store.read() as r:
            row = r.board_mapping(domain_id, resource_id)
            if row is None:
                raise BoardMappingRejectedError("no operator board mapping for this resource")
            flows = [i["flow_uid"] for i in r.intents()
                     if (json.loads(i["spec_json"]).get("source_domain"),
                         json.loads(i["spec_json"]).get("source_resource")) == (domain_id, resource_id)]
        report = self.boards.board_report(key, mapping_from_row(key, row))
        report["mapping"] = self._mapping_json(row)
        report["flows"] = [self.flow_status_for(uid) for uid in flows]
        return report

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _parse_intent(raw: Mapping[str, Any]) -> tuple[FlowIntent, bool]:
        uid = str(raw["flow_uid"])
        if not uid or len(uid) > 64:
            raise AuthorizationError("invalid flow_uid")
        generation = int(raw["generation"])
        if generation < 1:
            raise AuthorizationError("invalid generation")
        intent = FlowIntent(
            flow_uid=uid, generation=generation,
            source_domain=require_ident(raw["source_domain"], "source_domain"),
            source_resource=require_ident(raw["source_resource"], "source_resource"),
            destination_domain=require_ident(raw["destination_domain"], "destination_domain"),
            destination_target=require_ident(raw["destination_target"], "destination_target"),
            schema=str(raw.get("schema", OBSERVATION_SCHEMA)),
            enabled=raw.get("enabled", True) is True,
        )
        return intent, raw.get("deleting") is True


__all__ = ["Coordinator", "StoreConflictError"]
