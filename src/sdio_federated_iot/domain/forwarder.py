"""Source forwarding B -> A (Windows B).

PROVISIONAL CONTRACTS: Windows A's common/ modules (models, topics, clock) are
not in this checkout. The records and topic builders below follow specification
sections 6-9 and must be REPLACED by imports from common/ once available.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from .mqtt_client import MAX_PAYLOAD_BYTES, Message, MessagingPort, MqttError

SCHEMA = "traffic.observation.v1"
TARGET_SLOT = "upstream-traffic"
MAX_LEASE_SECONDS = 10
MAX_AGE_SECONDS = 5
FUTURE_TOLERANCE_SECONDS = 1
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\Z")


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def utc_now(self) -> datetime: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)


class InvalidPayload(ValueError):
    pass


def _ident(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise InvalidPayload(f"bad {name}")
    return value


def _int(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:  # rejects bool and float
        raise InvalidPayload(f"bad {name}")
    return value


def observation_topic(domain: str, resource: str) -> str:
    return f"domains/{_ident(domain, 'domain')}/resources/{_ident(resource, 'resource')}/observations"


def ingress_topic(target: str, source: str, uid: str, revision: int) -> str:
    return (
        f"domains/{_ident(target, 'target')}/federation/ingress/"
        f"{_ident(source, 'source')}/{_ident(uid, 'uid')}/{revision}"
    )


def density_for(count: int) -> str:
    return "LOW" if count <= 9 else "MEDIUM" if count <= 19 else "HIGH"


@dataclass(frozen=True)
class Observation:
    resource_id: str
    domain_id: str
    boot_id: str
    sequence: int
    observed_at: str  # original RFC3339 text, never rewritten
    vehicle_count: int
    traffic_density: str

    FIELDS = frozenset(
        {"schema", "resource_id", "domain_id", "boot_id", "sequence", "observed_at", "vehicle_count", "traffic_density"}
    )

    @classmethod
    def from_wire(cls, data: Any) -> "Observation":
        if not isinstance(data, dict) or set(data) != cls.FIELDS:
            raise InvalidPayload("wrong observation fields")
        if data["schema"] != SCHEMA:
            raise InvalidPayload("wrong schema")
        try:
            uuid.UUID(data["boot_id"])
            parsed = datetime.fromisoformat(data["observed_at"])
        except (TypeError, ValueError, AttributeError) as exc:
            raise InvalidPayload("bad boot_id or observed_at") from exc
        if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
            raise InvalidPayload("observed_at must be UTC")
        count = _int(data["vehicle_count"], "vehicle_count", 0, 100)
        if data["traffic_density"] != density_for(count):
            raise InvalidPayload("density does not match count")
        return cls(
            _ident(data["resource_id"], "resource_id"),
            _ident(data["domain_id"], "domain_id"),
            data["boot_id"],
            _int(data["sequence"], "sequence", 0, 2**63 - 1),
            data["observed_at"],
            count,
            data["traffic_density"],
        )

    @classmethod
    def parse(cls, payload: bytes) -> "Observation":
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise InvalidPayload("payload too large")
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise InvalidPayload("not JSON") from exc
        return cls.from_wire(data)

    def to_wire(self) -> dict:
        return {"schema": SCHEMA, **{k: getattr(self, k) for k in self.__dataclass_fields__}}

    def age_seconds(self, now: datetime) -> float:
        return (now - datetime.fromisoformat(self.observed_at)).total_seconds()

    def is_fresh(self, now: datetime, max_age: float = MAX_AGE_SECONDS) -> bool:
        return -FUTURE_TOLERANCE_SECONDS <= self.age_seconds(now) <= max_age


@dataclass(frozen=True)
class Assignment:
    uid: str
    generation: int
    revision: int
    role: str
    source_domain: str
    source_resource: str
    target_domain: str
    target_slot: str
    source_topic: str
    peer_host: str
    peer_port: int
    ingress_topic: str
    max_age_seconds: int
    lease_seconds: int

    @classmethod
    def from_wire(cls, data: Any) -> "Assignment":
        """Strict parse of the flat assignment in specification section 8.2."""
        try:
            if data["schema"] != SCHEMA or data["target_slot"] != TARGET_SLOT:
                raise InvalidPayload("unsupported schema or slot")
            if data["role"] not in ("source", "destination"):
                raise InvalidPayload("bad role")
            a = cls(
                uid=_ident(data["uid"], "uid"),
                generation=_int(data["generation"], "generation", 0, 2**63 - 1),
                revision=_int(data["revision"], "revision", 0, 2**63 - 1),
                role=data["role"],
                source_domain=_ident(data["source_domain"], "source_domain"),
                source_resource=_ident(data["source_resource"], "source_resource"),
                target_domain=_ident(data["target_domain"], "target_domain"),
                target_slot=data["target_slot"],
                source_topic=data["source_topic"],
                peer_host=str(data["peer_endpoint"]["host"]),
                peer_port=_int(data["peer_endpoint"]["port"], "port", 1, 65535),
                ingress_topic=data["ingress_topic"],
                max_age_seconds=_int(data["max_age_seconds"], "max_age_seconds", 1, MAX_AGE_SECONDS),
                lease_seconds=_int(data["lease_seconds"], "lease_seconds", 0, MAX_LEASE_SECONDS),
            )
        except (KeyError, TypeError) as exc:
            raise InvalidPayload("missing or malformed assignment field") from exc
        # Topics must be exactly the canonical ones: no arbitrary subscribe/publish.
        if a.source_topic != observation_topic(a.source_domain, a.source_resource):
            raise InvalidPayload("non-canonical source_topic")
        if a.ingress_topic != ingress_topic(a.target_domain, a.source_domain, a.uid, a.revision):
            raise InvalidPayload("non-canonical ingress_topic")
        return a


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
    high_water: tuple[str, int] | None = None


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
            a.role != "source"
            or a.source_domain != self._domain
            or a.target_domain == self._domain
            or session_id != self._session
            or self._allow.get(a.target_domain) != (a.peer_host, a.peer_port)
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
            observation = Observation.parse(message.payload)
        except InvalidPayload:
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
        if not observation.is_fresh(self._clock.utc_now(), a.max_age_seconds):
            return self._drop("stale")
        mark = route.high_water
        if mark is not None and mark[0] == observation.boot_id and observation.sequence <= mark[1]:
            return self._drop("duplicate")
        if now - route.last_sent < self._min_interval:
            return self._drop("rate")
        envelope = {
            "flow_uid": a.uid,
            "assignment_revision": a.revision,
            "target_domain": a.target_domain,
            "target_slot": a.target_slot,
            "observation": observation.to_wire(),
        }
        payload = json.dumps(envelope, separators=(",", ":")).encode()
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
