"""Source forwarding B -> A (Windows B). Wire models, topics and clock come from common/."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from ..common.clock import Clock
from ..common.models import Assignment, Observation, Role, RouteEnvelope, parse_wire
from .mqtt_client import Message, MessagingPort, MqttError

TARGET_SLOT = "upstream-traffic"
MAX_AGE_SECONDS = 5
FUTURE_TOLERANCE_SECONDS = 1


def is_fresh(observation: Observation, clock: Clock, max_age: float = MAX_AGE_SECONDS) -> bool:
    age = (clock.utc_now() - observation.observed_at).total_seconds()
    return -FUTURE_TOLERANCE_SECONDS <= age <= max_age


@dataclass
class _Route:
    assignment: Assignment
    session_id: str
    deadline: float
    handler: Callable[[Message], None] | None = None
    peer: MessagingPort | None = None
    active: bool = False
    forwarded: int = 0
    last_sent: float = float("-inf")
    high_water: tuple[object, int] | None = None


class SourceForwarder:
    """Single-loop owner of source routes. Never touches WAMP or a provider."""

    def __init__(
        self,
        domain_id: str,
        local: MessagingPort,
        peer_factory: Callable[[str], MessagingPort],
        peer_allowlist: dict[str, tuple[str, int]],
        export_allowed: Callable[[str], bool],
        clock: Clock,
        *,
        min_interval: float = 0.2,
    ) -> None:
        self._domain = domain_id
        self._local = local
        self._peer_factory = peer_factory  # target domain -> client with trusted credentials
        self._allow = dict(peer_allowlist)
        self._export_allowed = export_allowed
        self._clock = clock
        self._min_interval = min_interval
        self._routes: dict[str, _Route] = {}
        self._peers: dict[str, MessagingPort] = {}
        self._session: str | None = None
        self.dropped: dict[str, int] = {}

    def _drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    async def set_session(self, session_id: str | None) -> None:
        if session_id != self._session:
            self._session = session_id
            for route in list(self._routes.values()):
                await self._discard(route)

    def has_route(self, uid: str, revision: int) -> bool:
        route = self._routes.get(uid)
        return route is not None and route.active and route.assignment.revision == revision

    def renew(self, uid: str, revision: int, deadline: float) -> bool:
        """Same-revision renewal: extend only, no resubscribe or reconnect."""
        if not self.has_route(uid, revision) or self._clock.monotonic() >= self._routes[uid].deadline:
            return False
        self._routes[uid].deadline = deadline
        return True

    async def install_source(self, assignment: Assignment, *, deadline: float, session_id: str) -> bool:
        """True only when the route is effective; False means do not ACK."""
        a = assignment
        if (
            a.role is not Role.SOURCE
            or a.source_domain != self._domain
            or a.target_slot != TARGET_SLOT
            or session_id != self._session
            or self._allow.get(a.target_domain) != (a.peer_endpoint.host, a.peer_endpoint.port)
            or not self._export_allowed(a.source_resource)
            or self._clock.monotonic() >= deadline
        ):
            return False
        old = self._routes.get(a.uid)
        if old is not None:
            if old.assignment.revision > a.revision:
                return False
            await self._discard(old)
        route = _Route(a, session_id, deadline)
        self._routes[a.uid] = route  # pending: a concurrent remove() cancels it

        def handler(message: Message) -> None:
            self._on_local_message(a, message)

        try:
            peer = self._peers.get(a.target_domain)
            if peer is None:
                peer = self._peers[a.target_domain] = self._peer_factory(a.target_domain)
            await peer.connect()
            route.peer = peer
            await self._local.subscribe(a.source_topic, handler)
            route.handler = handler
        except MqttError:
            await self._discard(route)
            return False
        # Recheck after the awaits: stale late completions are removed, not ACKed.
        if self._routes.get(a.uid) is not route or session_id != self._session or self._clock.monotonic() >= route.deadline:
            await self._discard(route)
            return False
        route.active = True
        return True

    async def remove(self, uid: str, revision: int) -> None:
        route = self._routes.get(uid)
        if route is not None and route.assignment.revision == revision:
            await self._discard(route)

    async def _discard(self, route: _Route) -> None:
        a = route.assignment
        route.active = False
        if self._routes.get(a.uid) is route:
            del self._routes[a.uid]
        if route.handler is not None:
            handler, route.handler = route.handler, None
            await self._local.unsubscribe(a.source_topic, handler)
        if not any(r.assignment.target_domain == a.target_domain for r in self._routes.values()):
            peer = self._peers.pop(a.target_domain, None)
            if peer is not None:
                await peer.close()

    def _on_local_message(self, assignment: Assignment, message: Message) -> None:
        route = self._routes.get(assignment.uid)
        if route is None or route.assignment.revision != assignment.revision:
            return
        try:
            observation = parse_wire(Observation, message.payload)
        except ValueError:
            self._drop("invalid")
            return
        self._forward(route, observation)

    def on_observation(self, observation: Observation) -> None:
        for route in list(self._routes.values()):
            self._forward(route, observation)

    def _forward(self, route: _Route, observation: Observation) -> None:
        a = route.assignment
        now = self._clock.monotonic()
        if not route.active or observation.domain_id != self._domain or observation.resource_id != a.source_resource:
            return
        if route.session_id != self._session or now >= route.deadline:
            return self._drop("expired")
        if not self._export_allowed(observation.resource_id):
            return self._drop("export_denied")
        if not is_fresh(observation, self._clock, a.max_age_seconds):
            return self._drop("stale")
        mark = route.high_water
        if mark is not None and mark[0] == observation.boot_id and observation.sequence <= mark[1]:
            return self._drop("duplicate")
        if now - route.last_sent < self._min_interval:
            return self._drop("rate")
        payload = RouteEnvelope(
            flow_uid=a.uid,
            assignment_revision=a.revision,
            target_domain=a.target_domain,
            target_slot=a.target_slot,
            observation=observation,
        ).model_dump_json().encode()
        if not route.peer.publish(a.ingress_topic, payload, a.max_age_seconds):
            return self._drop("peer_unavailable")
        route.high_water = (observation.boot_id, observation.sequence)
        route.last_sent = now
        route.forwarded += 1  # publication attempts, not destination acceptance

    async def expire(self, now: float) -> list[Assignment]:
        expired = [r for r in self._routes.values() if now >= r.deadline]
        for route in expired:
            await self._discard(route)
        return [r.assignment for r in expired]

    def route_health(self) -> list[dict]:
        return [
            {
                "uid": r.assignment.uid,
                "revision": r.assignment.revision,
                "role": "source",
                "connected": bool(r.peer and r.peer.is_connected()),
                "forwarded_count": r.forwarded,
            }
            for r in self._routes.values()
            if r.active
        ]
