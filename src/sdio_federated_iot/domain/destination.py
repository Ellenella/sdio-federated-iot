"""Destination endpoint: DestinationMapper + exact ingress subscription + ACKs.

The shared agent (Windows B-owned ``agent.py``) calls this A-owned boundary
for destination-role assignments.  It owns the asynchronous half of spec
§7.4/§8.2 that the synchronous mapper cannot:

* Install ACK ``ok`` only after the exact ingress SUBACK, never on the
  subscribe call (spec §8.2).
* State is rechecked after every await; an install whose route was revoked,
  expired, replaced or whose session changed meanwhile is reported stale and
  its subscription released.
* Same-revision renewal extends the lease from the *poll start* and does not
  resubscribe (it does resubscribe if an earlier SUBACK failed).
* A successful (authoritative) poll removes the active destination route if
  it is missing; a failed poll is never passed here (agent's duty).
* Removal ACK ``ok`` means the mapper accepts nothing more for that route.
* A sweeper task expires leases on the local monotonic clock and releases
  subscriptions without WAMP.

All methods run on one asyncio loop; route changes are serialized by a lock.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from uuid import UUID

from ..common.bus import MessageBus
from ..common.clock import Clock
from ..common.control import DestinationRouteHealth, PollResponse
from ..common.errors import SdioError
from ..common.models import Ack, AckResult, Assignment, Operation, Role
from .input_mapper import DestinationMapper, InstallOutcome

DEFAULT_SWEEP_SECONDS = 0.2

_ACK_FOR_OUTCOME = {
    InstallOutcome.INSTALLED: AckResult.OK,
    InstallOutcome.RENEWED: AckResult.OK,
    InstallOutcome.INVALID_ASSIGNMENT: AckResult.INVALID,
    InstallOutcome.INVALID_POLL_START: AckResult.INVALID,
    InstallOutcome.STALE_SESSION: AckResult.STALE_SESSION,
    InstallOutcome.STALE_REVISION: AckResult.STALE_REVISION,
    InstallOutcome.SLOT_CONFLICT: AckResult.SLOT_CONFLICT,
    InstallOutcome.LEASE_EXPIRED: AckResult.TIMEOUT,
}


class DestinationEndpoint:
    def __init__(
        self,
        *,
        mapper: DestinationMapper,
        bus: MessageBus,
        clock: Clock,
        logger,
        sweep_seconds: float = DEFAULT_SWEEP_SECONDS,
    ) -> None:
        self._mapper = mapper
        self._bus = bus
        self._clock = clock
        self._logger = logger
        self._sweep_seconds = sweep_seconds
        self._lock = asyncio.Lock()
        self._subscribed: set[str] = set()

    @property
    def subscribed_topics(self) -> frozenset[str]:
        return frozenset(self._subscribed)

    # --- agent-facing operations --------------------------------------

    async def begin_session(self, session_id: UUID) -> None:
        async with self._lock:
            self._mapper.begin_session(session_id)
            await self._release_unused()

    async def install(
        self, assignment: Assignment, *, session_id: UUID, poll_started_monotonic: float
    ) -> Ack:
        async with self._lock:
            result = self._mapper.install_destination(
                assignment, session_id=session_id, poll_started_monotonic=poll_started_monotonic
            )
            if not result.accepted:
                return self._ack(assignment, session_id, Operation.INSTALL, _ACK_FOR_OUTCOME[result.outcome],
                                 result.outcome.value)
            topic = assignment.ingress_topic
            if topic not in self._subscribed:
                try:
                    await self._bus.subscribe(topic, self._on_ingress, qos=1)
                except (SdioError, OSError, ValueError) as exc:
                    self._logger.emit("destination_install_failed", level="WARNING",
                                      flow_uid=assignment.uid, revision=assignment.revision,
                                      reason=type(exc).__name__)
                    return self._ack(assignment, session_id, Operation.INSTALL, AckResult.UNAVAILABLE,
                                     "subscribe_failed")
                self._subscribed.add(topic)
                # Recheck after the await: the route may have been revoked,
                # expired, replaced, or the session changed meanwhile.
                stale = self._stale_reason(assignment, session_id)
                if stale is not None:
                    await self._release_unused()
                    return self._ack(assignment, session_id, Operation.INSTALL, stale, "changed_during_install")
                self._logger.emit("destination_installed", flow_uid=assignment.uid,
                                  generation=assignment.generation, revision=assignment.revision,
                                  outcome=result.outcome.value)
            return self._ack(assignment, session_id, Operation.INSTALL, AckResult.OK, None)

    async def remove(self, uid: str, revision: int, *, session_id: UUID) -> Ack:
        async with self._lock:
            active = self._mapper.active_assignment
            self._mapper.revoke(uid, revision)
            await self._release_unused()
            self._logger.emit("route_removed", flow_uid=uid, revision=revision, reason="removed")
            return Ack(session_id=session_id, uid=uid, revision=revision, role=Role.DESTINATION,
                       operation=Operation.REMOVE, result=AckResult.OK,
                       reason=None if active is not None else "not_active")

    async def apply_poll(self, response: PollResponse, *, poll_started_monotonic: float) -> list[Ack]:
        """Apply one SUCCESSFUL poll's destination assignments (full set)."""

        session_id = response.session_id
        wanted = [a for a in response.assignments if a.role is Role.DESTINATION]
        acks: list[Ack] = []
        active = self._mapper.active_assignment
        if active is not None and not any(
            a.uid == active.uid and a.revision == active.revision for a in wanted
        ):
            acks.append(await self.remove(active.uid, active.revision, session_id=session_id))
        for assignment in wanted:
            acks.append(await self.install(
                assignment, session_id=session_id, poll_started_monotonic=poll_started_monotonic))
        return acks

    def route_health(self) -> tuple[DestinationRouteHealth, ...]:
        return self._mapper.route_health()

    # --- local timers ---------------------------------------------------

    async def sweep_once(self) -> bool:
        async with self._lock:
            before = self._mapper.active_assignment
            expired = self._mapper.sweep()
            if expired and before is not None:
                self._logger.emit("lease_expired", flow_uid=before.uid, revision=before.revision)
            await self._release_unused()
            return expired

    async def run_sweeper(self, stop: asyncio.Event) -> None:
        """Expire leases locally; keeps running when WAMP is down."""

        while not stop.is_set():
            await self.sweep_once()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._sweep_seconds)
            except TimeoutError:
                pass

    # --- internals --------------------------------------------------------

    def _on_ingress(self, topic: str, payload: bytes) -> None:
        result = self._mapper.accept(topic, payload)
        active = self._mapper.active_assignment
        fields = {}
        if active is not None and active.ingress_topic == topic:
            fields = {"flow_uid": active.uid, "revision": active.revision}
        if result.accepted:
            self._logger.emit("input_accepted", **fields)
        else:
            self._logger.emit("input_rejected", level="WARNING", reason=result.reason.value, **fields)

    def _stale_reason(self, assignment: Assignment, session_id: UUID) -> AckResult | None:
        if self._mapper.current_session_id != session_id:
            return AckResult.STALE_SESSION
        active = self._mapper.active_assignment
        if active is None:
            return AckResult.TIMEOUT
        if (active.uid, active.revision) != (assignment.uid, assignment.revision):
            return AckResult.STALE_REVISION
        return None

    async def _release_unused(self) -> None:
        active = self._mapper.active_assignment
        keep: Iterable[str] = () if active is None else (active.ingress_topic,)
        for topic in sorted(self._subscribed - set(keep)):
            self._subscribed.discard(topic)
            try:
                await self._bus.unsubscribe(topic)
            except (SdioError, OSError, ValueError) as exc:
                # The mapper already rejects this topic; log and move on.
                self._logger.emit("unsubscribe_failed", level="WARNING", reason=type(exc).__name__)

    @staticmethod
    def _ack(assignment: Assignment, session_id: UUID, operation: Operation,
             result: AckResult, reason: str | None) -> Ack:
        return Ack(session_id=session_id, uid=assignment.uid, revision=assignment.revision,
                   role=Role.DESTINATION, operation=operation, result=result, reason=reason)
