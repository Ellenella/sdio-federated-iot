"""IOFlow reconciler: desired snapshots + status only.

- Kubernetes owns IOFlow intent; IOFlow is NOT a Crossplane managed resource.
- One reconciler instance. It never touches SQLite and never allocates
  revisions: it sends FULL desired snapshots to the coordinator
  (``sync_intents``) and reads back per-flow status.
- A failed list is NOT an authoritative empty set: nothing is synced, so the
  coordinator's intent authority lapses on its own timer instead of every
  flow being disabled.
- The cleanup finalizer is persisted BEFORE a flow is offered for routing;
  an object whose finalizer could not be persisted is synced as disabled.
- Status patches carry UID + generation preconditions (client side); spec is
  never written.
- The finalizer is removed only after the coordinator reports
  cleanup_complete (removal ACKs or proven conservative expiry).
- Flow deletion never deletes, updates or unmaps a board.
- Control transport failure (spec §10): the coordinator could not be asked, so
  endpoint state is NOT fabricated. The first failed pass only adds the
  ManagementUnreachable condition to the last known status; once the coordinator
  has been unreachable longer than the longest lease (every grant has expired at
  the agents by then), enabled flows go Degraded with dataFresh=false and reason
  "management unreachable". The next successful pass writes normal status and
  sets the condition False.
"""

from __future__ import annotations

import copy
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Protocol

from federation.contracts import MAX_ENDPOINT_LEASE_S, ROLE_RECONCILER, SessionInfo, is_valid_ident
from federation.errors import NotAuthoritativeError
from sdio.ioflow import IOFLOW_FINALIZER, FlowPhase, IOFlowObject, IOFlowStatus

log = logging.getLogger("sdio.reconciler")

COND_MANAGEMENT_UNREACHABLE = "ManagementUnreachable"
# Longer than any grant can outlive its last renewal: degrade only after this.
UNREACHABLE_DEGRADE_AFTER_S = float(MAX_ENDPOINT_LEASE_S)
REASON_MANAGEMENT_UNREACHABLE = "management unreachable"
_DEGRADABLE = (FlowPhase.CONFIGURED, FlowPhase.DATA_FRESH, FlowPhase.PENDING, FlowPhase.DEGRADED)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def set_condition(conditions: list[dict[str, Any]], ctype: str, status: str, reason: str, message: str,
                  now: str) -> list[dict[str, Any]]:
    """Return a copy with ``ctype`` set; lastTransitionTime changes only when status does."""
    out = [dict(c) for c in conditions if c.get("type") != ctype]
    prev = next((c for c in conditions if c.get("type") == ctype), None)
    since = prev.get("lastTransitionTime") if prev and prev.get("status") == status else None
    out.append({"type": ctype, "status": status, "reason": reason, "message": message[:512],
                "lastTransitionTime": since or now})
    return out


class IOFlowClient(Protocol):
    def list_ioflows(self) -> list[IOFlowObject]: ...

    def patch_status(self, obj: IOFlowObject, status: IOFlowStatus) -> None: ...

    def ensure_finalizer(self, obj: IOFlowObject) -> IOFlowObject: ...

    def remove_finalizer(self, obj: IOFlowObject) -> None: ...


class CoordinatorIntentAPI(Protocol):
    """Reconciler's ONLY view of the coordinator (exact WAMP procedures
    sdio.coordinator.v1.sync_intents / flow_status in deployment)."""

    def sync_intents(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def flow_status(self, flow_uid: str) -> Mapping[str, Any]: ...


@dataclass
class InProcessCoordinatorAPI:
    """Isolated adapter: calls the coordinator as the authenticated reconciler."""

    coordinator: Any
    session: SessionInfo = field(default_factory=lambda: SessionInfo(
        domain_id="sdio-reconciler", session_id="reconciler-1",
        authid="sdio-reconciler", authrole=ROLE_RECONCILER))

    def sync_intents(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        return self.coordinator.sync_intents(self.session, request)

    def flow_status(self, flow_uid: str) -> Mapping[str, Any]:
        return self.coordinator.flow_status(self.session, flow_uid)


@dataclass
class ReconcileResult:
    uid: str
    phase: FlowPhase
    reason: str
    route_revision: Optional[int] = None
    board_delete_attempted: bool = False  # always False: boards are never touched
    finalizer_removed: bool = False


@dataclass
class IOFlowReconciler:
    api: CoordinatorIntentAPI
    client: IOFlowClient
    epoch: str = field(default_factory=lambda: uuid.uuid4().hex)
    _seq: int = 0
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], str] = _utc_now
    _unreachable_since: Optional[float] = None

    def reconcile_all(self) -> list[ReconcileResult]:
        try:
            objects = self.client.list_ioflows()
        except Exception as exc:  # noqa: BLE001
            raise NotAuthoritativeError(f"IOFlow list failed (not authoritative empty): {exc}") from exc

        entries: list[tuple[IOFlowObject, Optional[str], bool]] = []  # obj, invalid_reason, finalizer_ok
        intents: list[dict[str, Any]] = []
        for obj in objects:
            invalid = validate_spec(obj)
            finalizer_ok = IOFLOW_FINALIZER in obj.finalizers
            if not obj.deleting and not finalizer_ok and invalid is None:
                try:
                    obj = self.client.ensure_finalizer(obj)
                    finalizer_ok = IOFLOW_FINALIZER in obj.finalizers
                except Exception:  # noqa: BLE001
                    finalizer_ok = False
            entries.append((obj, invalid, finalizer_ok))
            if invalid is not None:
                continue  # omitted from the full snapshot => no routes
            intents.append({
                "flow_uid": obj.uid,
                "generation": obj.generation,
                "source_domain": obj.spec.source_domain,
                "source_resource": obj.spec.source_resource,
                "destination_domain": obj.spec.destination_domain,
                "destination_target": obj.spec.destination_target,
                "schema": obj.spec.schema,
                # Not offered for routing until the finalizer is persisted.
                "enabled": bool(obj.spec.enabled and finalizer_ok),
                "deleting": obj.deleting,
            })

        self._seq += 1
        try:
            reply = self.api.sync_intents({"epoch": self.epoch, "seq": self._seq, "full": True, "intents": intents})
        except Exception as exc:  # noqa: BLE001 - control transport failure (spec §10)
            self._mark_unreachable([e[0] for e in entries], exc)
            raise NotAuthoritativeError(f"coordinator unreachable: {exc}") from exc
        if self._unreachable_since is not None:
            log.info("coordinator reachable again after %.1fs", self.clock() - self._unreachable_since)
        self._unreachable_since = None
        statuses: Mapping[str, Mapping[str, Any]] = reply.get("statuses") or {}

        results = []
        for obj, invalid, finalizer_ok in entries:
            results.append(self._apply(obj, invalid, finalizer_ok, statuses.get(obj.uid)))
        return results

    def _mark_unreachable(self, objs: list[IOFlowObject], exc: Exception) -> None:
        """Status-only reaction to a failed sync; never touches routes or spec."""
        now = self.clock()
        first = self._unreachable_since is None
        if first:
            self._unreachable_since = now
        down = now - self._unreachable_since
        degrade = down > UNREACHABLE_DEGRADE_AFTER_S
        msg = f"coordinator not reachable for {down:.1f}s: {exc}"
        for obj in objs:
            st = copy.deepcopy(obj.status)
            before = (st.phase, st.data_fresh, any(c.get("type") == COND_MANAGEMENT_UNREACHABLE
                                                   and c.get("status") == "True" for c in st.conditions))
            st.conditions = set_condition(st.conditions, COND_MANAGEMENT_UNREACHABLE, "True",
                                          "ControlTransportFailure", msg, self.wall())
            if degrade and obj.spec.enabled and not obj.deleting and st.phase in _DEGRADABLE:
                st.phase, st.reason = FlowPhase.DEGRADED, REASON_MANAGEMENT_UNREACHABLE
            if degrade:
                st.data_fresh = False   # no fresh evidence can exist without the coordinator
            st.observed_generation = st.observed_generation or obj.generation
            try:
                self.client.patch_status(obj, st)
            except Exception as pexc:  # noqa: BLE001 - K8s may be down too; retried next pass
                log.warning("status patch for %s failed while coordinator unreachable: %s", obj.uid, pexc)
                continue
            after = (st.phase, st.data_fresh, True)
            if before != after:
                log.warning("flow %s: ManagementUnreachable (%.1fs) phase=%s dataFresh=%s",
                            obj.uid, down, st.phase.value, st.data_fresh)

    def _apply(self, obj: IOFlowObject, invalid: Optional[str], finalizer_ok: bool,
               st: Optional[Mapping[str, Any]]) -> ReconcileResult:
        status = IOFlowStatus(observed_generation=obj.generation)
        status.conditions = set_condition(obj.status.conditions, COND_MANAGEMENT_UNREACHABLE, "False",
                                          "CoordinatorReachable", "coordinator answered the last sync", self.wall())
        if invalid is not None:
            status.phase, status.reason = FlowPhase.INVALID, invalid
        elif st is None:
            status.phase, status.reason = FlowPhase.DEGRADED, "coordinator returned no status"
        elif obj.deleting:
            status.phase = FlowPhase.CLEANUP
            status.cleanup_complete = bool(st.get("cleanup_complete"))
            status.reason = ("routes removed/expired; board retained" if status.cleanup_complete
                             else "awaiting removal ACK or conservative expiry; board retained")
        elif not finalizer_ok:
            status.phase, status.reason = FlowPhase.PENDING, "cleanup finalizer not persisted; not offered"
        elif not obj.spec.enabled:
            status.phase, status.reason = FlowPhase.PENDING, "disabled"
            status.cleanup_complete = bool(st.get("cleanup_complete"))
        else:
            status.route_revision = st.get("route_revision")
            status.configured = bool(st.get("configured"))
            decision, reason = st.get("decision"), str(st.get("reason") or "")
            if decision == "denied":
                status.phase, status.reason = FlowPhase.DENIED, reason
            elif "authority lapsed" in reason:
                status.phase, status.reason = FlowPhase.DEGRADED, reason
            elif status.configured:
                status.phase, status.reason = FlowPhase.CONFIGURED, "destination and source ACKed current revision"
            else:
                status.phase, status.reason = FlowPhase.PENDING, reason or "awaiting endpoint ACKs"
        # dataFresh is edge evidence: the coordinator's view of the destination's accepted
        # samples for the current revision (spec §9.3). Never inferred here.
        status.data_fresh = bool(st and status.phase is FlowPhase.CONFIGURED and st.get("data_fresh"))

        if invalid is not None and obj.deleting:
            # Earlier valid revisions may still hold routes: ask, never assume.
            prior = self.api.flow_status(obj.uid)
            status.phase = FlowPhase.CLEANUP
            status.cleanup_complete = bool(prior.get("cleanup_complete")) or not prior.get("known")
        self.client.patch_status(obj, status)
        removed = False
        if obj.deleting and IOFLOW_FINALIZER in obj.finalizers and status.cleanup_complete:
            self.client.remove_finalizer(obj)
            removed = True
        return ReconcileResult(uid=obj.uid, phase=status.phase, reason=status.reason,
                               route_revision=status.route_revision, finalizer_removed=removed)


def validate_spec(obj: IOFlowObject) -> Optional[str]:
    s = obj.spec
    for value, what in ((s.source_domain, "sourceDomain"), (s.source_resource, "sourceResource"),
                        (s.destination_domain, "destinationDomain"), (s.destination_target, "destinationTarget")):
        if not is_valid_ident(value):
            return f"invalid {what}"
    if s.source_domain == s.destination_domain:
        return "sourceDomain and destinationDomain must differ"
    return None


@dataclass
class InMemoryIOFlowClient:
    """Isolated-test client. NOT cluster evidence."""

    objects: dict[str, IOFlowObject] = field(default_factory=dict)
    status_patches: list[tuple[str, IOFlowStatus]] = field(default_factory=list)
    board_deletes: list[str] = field(default_factory=list)
    fail_finalizer: bool = False

    def list_ioflows(self) -> list[IOFlowObject]:
        return list(self.objects.values())

    def patch_status(self, obj: IOFlowObject, status: IOFlowStatus) -> None:
        cur = self.objects.get(obj.uid)
        if cur is None or cur.generation != status.observed_generation:
            return  # precondition failed: object replaced or generation moved
        cur.status = status
        self.status_patches.append((obj.uid, status))

    def ensure_finalizer(self, obj: IOFlowObject) -> IOFlowObject:
        if self.fail_finalizer:
            raise RuntimeError("conflict")
        if IOFLOW_FINALIZER not in obj.finalizers:
            obj.finalizers.append(IOFLOW_FINALIZER)
        return obj

    def remove_finalizer(self, obj: IOFlowObject) -> None:
        obj.finalizers = [f for f in obj.finalizers if f != IOFLOW_FINALIZER]
        if obj.deleting and not obj.finalizers:
            self.objects.pop(obj.uid, None)  # API server would now delete it

    def delete_board(self, board_id: str) -> None:
        """Never called by the reconciler; present so tests can detect misuse."""
        self.board_deletes.append(board_id)
