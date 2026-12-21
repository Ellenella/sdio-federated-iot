"""One-shot authorized snapshots.

Rules:
- only authorized (exact URI, authenticated requester with its ACTIVE
  session, exportable source, integrated board eligibility from cache);
- correlated: the returned observation must echo the exact correlation_id;
- finite timeout in (0, SNAPSHOT_MAX_TIMEOUT_S]; the reader enforces it;
- no continuous observation path through WAMP: one call -> one reply;
- snapshots never write intents, routes, offers or slots (read-only store
  access) and therefore cannot activate a stream.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from federation.board_verifier import BoardVerifier
from federation.clocks import MonoClock, SystemClocks
from federation.contracts import (
    DOMAIN_LIVENESS_S,
    PROC_REQUEST_SNAPSHOT,
    SNAPSHOT_MAX_TIMEOUT_S,
    ResourceKey,
    SessionInfo,
    SnapshotRequest,
    SnapshotResult,
)
from federation.errors import SnapshotDeniedError
from federation.policy import PolicyEngine
from federation.route_allocator import inventory_item, mapping_from_row
from federation.sqlite_store import SqliteStore
from federation.wamp_authz import WampAuthorizer

_DENIED = "snapshot denied"  # uniform message: no metadata leak


class LocalReader(Protocol):
    def read_local(self, domain_id: str, resource_id: str, correlation_id: str,
                   timeout: float) -> Mapping[str, Any]: ...


@dataclass
class SnapshotService:
    store: SqliteStore
    policy: PolicyEngine
    boards: BoardVerifier
    reader: LocalReader
    authz: WampAuthorizer = field(default_factory=WampAuthorizer)
    clock: MonoClock = field(default_factory=SystemClocks)
    liveness_s: float = DOMAIN_LIVENESS_S

    def request_snapshot(self, caller: SessionInfo, request: SnapshotRequest) -> SnapshotResult:
        self.authorize(caller, request)
        observation = self.reader.read_local(request.source_domain, request.source_resource,
                                             request.correlation_id, request.timeout_seconds)
        return self.finish(request, observation)

    def authorize(self, caller: SessionInfo, request: SnapshotRequest) -> None:
        """Synchronous authorization (store reads only, no provider call)."""
        self.authz.require_call(caller, PROC_REQUEST_SNAPSHOT, claimed_domain=request.requester_domain)
        if request.requester_domain != caller.domain_id or request.requester_session != caller.session_id:
            raise SnapshotDeniedError(_DENIED)
        if not (0 < request.timeout_seconds <= SNAPSHOT_MAX_TIMEOUT_S):
            raise SnapshotDeniedError(f"timeout out of allowed bounds (0, {SNAPSHOT_MAX_TIMEOUT_S}]")
        if not request.correlation_id or len(request.correlation_id) > 64:
            raise SnapshotDeniedError("correlation_id required (max 64 chars)")

        now = self.clock.monotonic()
        key = ResourceKey(request.source_domain, request.source_resource)
        with self.store.read() as r:
            req_sess = r.active_session(caller.domain_id)
            src_sess = r.active_session(request.source_domain)
            inventory = [inventory_item(x) for x in r.domain_inventory(request.source_domain)]
            mapping = mapping_from_row(key, r.board_mapping(*key.as_tuple()))

        if req_sess is None or req_sess["session_id"] != caller.session_id:
            raise SnapshotDeniedError(_DENIED)
        if src_sess is None or src_sess["last_seen_mono"] is None or now - float(src_sess["last_seen_mono"]) > self.liveness_s:
            raise SnapshotDeniedError(_DENIED)
        board_ok = True
        if self.boards.integrated:
            try:
                self.boards.eligible(key, mapping)
            except Exception:  # noqa: BLE001
                board_ok = False
        if not self.policy.may_disclose(resource=key, inventory=inventory, board_eligible=board_ok,
                                        integrated=self.boards.integrated):
            raise SnapshotDeniedError(_DENIED)

    @staticmethod
    def finish(request: SnapshotRequest, observation: Any) -> SnapshotResult:
        if not isinstance(observation, Mapping) or observation.get("correlation_id") != request.correlation_id:
            raise SnapshotDeniedError("correlation mismatch")
        return SnapshotResult(correlation_id=request.correlation_id, observation=dict(observation),
                              source_domain=request.source_domain, source_resource=request.source_resource)


def new_correlation_id() -> str:
    return uuid.uuid4().hex


@dataclass
class StaticLocalReader:
    """Isolated-test double. NOT LAN evidence."""

    payload: Mapping[str, Any]
    echo_correlation: bool = True
    calls: int = 0

    def read_local(self, domain_id: str, resource_id: str, correlation_id: str,
                   timeout: float) -> Mapping[str, Any]:
        self.calls += 1
        data = dict(self.payload)
        if self.echo_correlation:
            data["correlation_id"] = correlation_id
        return data
