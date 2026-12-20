"""Destination authorization boundary and stable local-input mapping.

``DestinationMapper`` is the trusted Windows A destination boundary.  It owns
active destination grants, validates peer ingress messages against the active
grant, deduplicates observations, and publishes the unchanged ``RouteEnvelope``
wrapper to the stable local input topic.

The mapper is synchronous and owns all mutable authorization state under one
lock; callers may run it on their serialized asyncio loop or another single
owner.  It has no Paho, socket, or WAMP imports and uses only an injected
``Clock`` plus the narrow ``DestinationPublisher`` port.

Session semantics for the isolated M2 profile:

* Installs are tied to an authenticated ``session_id``.
* The first install binds the current session.  A new authenticated session
  must be announced with ``begin_session``; ``begin_session`` makes any active
  grant dormant and publishes an inactive status.
* A same-revision install from the new current session reactivates a dormant
  route while retaining its deduplication high-water marks.
* A route removed by revoke, removal, or lease expiry retires its revision;
  the same UID/revision can only be installed again after a fresh revision.

Bounds:

* Deduplication keeps at most ``max_tracked_boots`` most-recently-accepted
  ``(resource_id, boot_id)`` high-water marks per route revision.
* Retired revisions keep at most ``max_tombstoned_flows`` most-recently-used
  flow UIDs with their highest retired revision.
"""

from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Protocol, runtime_checkable
from uuid import UUID

from pydantic import ValidationError

from ..common.clock import Clock
from ..common.control import DestinationRouteHealth
from ..common.models import Assignment, Role, RouteEnvelope
from ..common.topics import input_status, local_input
from ..common.validation import validate_domain, validate_flow_uid, validate_identifier

MAX_PAYLOAD_BYTES = 8 * 1024
MAX_FUTURE_SOURCE_SECONDS = 1
DEFAULT_MAX_TRACKED_BOOTS = 64
DEFAULT_MAX_TOMBSTONED_FLOWS = 256


@runtime_checkable
class DestinationPublisher(Protocol):
    """Narrow publication port for stable input and inactive status messages."""

    def publish(
        self,
        topic: str,
        payload: bytes,
        *,
        qos: int,
        retain: bool,
    ) -> None:
        """Publish ``payload`` to ``topic`` with the requested QoS/retain flags."""

        ...


class AcceptanceReason(StrEnum):
    """Sanitized outcome reason for a candidate ingress message."""

    ACCEPTED = "accepted"
    INVALID_MESSAGE = "invalid_message"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    INVALID_PAYLOAD = "invalid_payload"
    NO_ACTIVE_ASSIGNMENT = "no_active_assignment"
    LEASE_EXPIRED = "lease_expired"
    TOPIC_MISMATCH = "topic_mismatch"
    FLOW_MISMATCH = "flow_mismatch"
    REVISION_MISMATCH = "revision_mismatch"
    TARGET_MISMATCH = "target_mismatch"
    SOURCE_MISMATCH = "source_mismatch"
    SCHEMA_MISMATCH = "schema_mismatch"
    STALE_OBSERVATION = "stale_observation"
    FUTURE_OBSERVATION = "future_observation"
    DUPLICATE_SEQUENCE = "duplicate_sequence"
    OUT_OF_ORDER_SEQUENCE = "out_of_order_sequence"


class InstallOutcome(StrEnum):
    """Outcome of installing, renewing, or rejecting a destination assignment."""

    INSTALLED = "installed"
    RENEWED = "renewed"
    INVALID_ASSIGNMENT = "invalid_assignment"
    INVALID_POLL_START = "invalid_poll_start"
    STALE_SESSION = "stale_session"
    STALE_REVISION = "stale_revision"
    SLOT_CONFLICT = "slot_conflict"
    LEASE_EXPIRED = "lease_expired"


class InactiveReason(StrEnum):
    """Status wire reasons for a destination route becoming inactive."""

    REVOKED = "Revoked"
    EXPIRED = "Expired"
    SESSION_CHANGED = "SessionChanged"


@dataclass(frozen=True, slots=True)
class AcceptanceResult:
    accepted: bool
    reason: AcceptanceReason


@dataclass(frozen=True, slots=True)
class InstallResult:
    outcome: InstallOutcome

    @property
    def accepted(self) -> bool:
        return self.outcome in (InstallOutcome.INSTALLED, InstallOutcome.RENEWED)


@dataclass(slots=True)
class _RouteState:
    assignment: Assignment
    session_id: UUID
    poll_started_monotonic: float
    deadline: float
    active: bool = True
    dedup: OrderedDict[tuple[str, UUID], int] = field(default_factory=OrderedDict)
    accepted_count: int = 0
    last_accepted_monotonic: float | None = None


def _finite_number(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be a finite number")
    return number


def _positive_bound(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _same_route_definition(left: Assignment, right: Assignment) -> bool:
    return (
        left.uid == right.uid
        and left.revision == right.revision
        and left.role is right.role
        and left.source_domain == right.source_domain
        and left.source_resource == right.source_resource
        and left.target_domain == right.target_domain
        and left.target_slot == right.target_slot
        and left.schema_ == right.schema_
        and left.source_topic == right.source_topic
        and left.peer_endpoint == right.peer_endpoint
        and left.ingress_topic == right.ingress_topic
    )


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"invalid JSON constant: {value}")


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _parse_envelope(raw: bytes) -> RouteEnvelope | None:
    try:
        text = raw.decode("utf-8")
        json.loads(
            text,
            object_pairs_hook=_strict_object_pairs,
            parse_constant=_reject_json_constant,
        )
        return RouteEnvelope.model_validate_json(text)
    except (UnicodeDecodeError, ValueError, ValidationError, RecursionError):
        return None


class DestinationMapper:
    """Owns destination grants and publishes validated stable local input."""

    def __init__(
        self,
        *,
        domain_id: str,
        target_slot: str,
        controller_id: str | None = None,
        clock: Clock,
        publisher: DestinationPublisher,
        max_tracked_boots: int = DEFAULT_MAX_TRACKED_BOOTS,
        max_tombstoned_flows: int = DEFAULT_MAX_TOMBSTONED_FLOWS,
    ) -> None:
        self._domain_id = validate_domain(domain_id)
        self._target_slot = validate_identifier(target_slot, "target_slot")
        self._controller_id = (
            None
            if controller_id is None
            else validate_identifier(controller_id, "controller_id")
        )
        if not isinstance(clock, Clock):
            raise TypeError("clock must implement Clock")
        if not isinstance(publisher, DestinationPublisher):
            raise TypeError("publisher must implement DestinationPublisher")
        self._clock = clock
        self._publisher = publisher
        self._max_tracked_boots = _positive_bound(
            max_tracked_boots, "max_tracked_boots"
        )
        self._max_tombstoned_flows = _positive_bound(
            max_tombstoned_flows, "max_tombstoned_flows"
        )
        self._input_topic = local_input(
            self._domain_id, self._target_slot, self._controller_id
        )
        self._status_topic = input_status(
            self._domain_id, self._target_slot, self._controller_id
        )
        self._lock = threading.RLock()
        self._current_session_id: UUID | None = None
        self._route: _RouteState | None = None
        self._retired: OrderedDict[str, int] = OrderedDict()

    @property
    def domain_id(self) -> str:
        return self._domain_id

    @property
    def target_slot(self) -> str:
        return self._target_slot

    @property
    def input_topic(self) -> str:
        return self._input_topic

    @property
    def status_topic(self) -> str:
        return self._status_topic

    @property
    def current_session_id(self) -> UUID | None:
        return self._current_session_id

    @property
    def active_assignment(self) -> Assignment | None:
        with self._lock:
            if self._route is None or not self._route.active:
                return None
            return self._route.assignment

    @property
    def deadline_monotonic(self) -> float | None:
        with self._lock:
            if self._route is None or not self._route.active:
                return None
            return self._route.deadline

    def begin_session(self, session_id: UUID) -> None:
        """Announce a newly authenticated agent session.

        Any active grant from a previous session becomes dormant and publishes
        an inactive status.  The route's deduplication state remains available
        only for a same-revision reinstall under the new current session until
        its old lease deadline passes or it is replaced/revoked.
        """

        if not isinstance(session_id, UUID):
            raise TypeError("session_id must be a UUID")
        with self._lock:
            now = self._clock.monotonic()
            self._expire_due(now)
            previous = self._current_session_id
            if previous == session_id:
                return
            self._current_session_id = session_id
            route = self._route
            if previous is not None and route is not None and route.active:
                route.active = False
                self._publish_status(route, InactiveReason.SESSION_CHANGED)

    def install_destination(
        self,
        assignment: Assignment,
        *,
        session_id: UUID,
        poll_started_monotonic: float,
    ) -> InstallResult:
        """Install or renew a destination assignment.

        The local deadline is always ``poll_started_monotonic + lease_seconds``;
        response arrival time never extends it.  A same-revision renewal keeps
        deduplication high-water marks and never shortens an existing deadline.
        """

        if not isinstance(assignment, Assignment):
            raise TypeError("assignment must be an Assignment")
        if not isinstance(session_id, UUID):
            raise TypeError("session_id must be a UUID")
        poll_start = _finite_number(poll_started_monotonic, "poll_started_monotonic")
        with self._lock:
            now = self._clock.monotonic()
            self._expire_due(now)
            if (
                assignment.role is not Role.DESTINATION
                or assignment.target_domain != self._domain_id
                or assignment.target_slot != self._target_slot
            ):
                return InstallResult(InstallOutcome.INVALID_ASSIGNMENT)
            if poll_start > now:
                return InstallResult(InstallOutcome.INVALID_POLL_START)
            if self._current_session_id is None:
                self._current_session_id = session_id
            elif self._current_session_id != session_id:
                return InstallResult(InstallOutcome.STALE_SESSION)

            retired_revision = self._retired.get(assignment.uid)
            if (
                retired_revision is not None
                and assignment.revision <= retired_revision
            ):
                return InstallResult(InstallOutcome.STALE_REVISION)

            deadline = poll_start + assignment.lease_seconds
            route = self._route
            if route is not None:
                same_uid = route.assignment.uid == assignment.uid
                same_revision = route.assignment.revision == assignment.revision
                if same_uid and assignment.revision < route.assignment.revision:
                    return InstallResult(InstallOutcome.STALE_REVISION)
                if same_uid and same_revision:
                    if not _same_route_definition(route.assignment, assignment):
                        return InstallResult(InstallOutcome.INVALID_ASSIGNMENT)
                    if deadline <= now:
                        return InstallResult(InstallOutcome.LEASE_EXPIRED)
                    route.assignment = assignment
                    route.session_id = session_id
                    route.poll_started_monotonic = poll_start
                    route.deadline = max(route.deadline, deadline)
                    route.active = True
                    return InstallResult(InstallOutcome.RENEWED)
                if route.active:
                    return InstallResult(InstallOutcome.SLOT_CONFLICT)
                self._retire(route.assignment.uid, route.assignment.revision)
                self._route = None

            if deadline <= now:
                return InstallResult(InstallOutcome.LEASE_EXPIRED)
            self._route = _RouteState(
                assignment=assignment,
                session_id=session_id,
                poll_started_monotonic=poll_start,
                deadline=deadline,
            )
            return InstallResult(InstallOutcome.INSTALLED)

    def revoke(self, uid: str, revision: int) -> bool:
        """Revoke a route by exact UID/revision.

        Returns ``True`` when an active grant was removed and an inactive
        status was published.  The revision is retired even when it was not
        active so it cannot be installed later.
        """

        flow_uid = validate_flow_uid(uid)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be an integer >= 1")
        with self._lock:
            self._expire_due(self._clock.monotonic())
            route = self._route
            removed_active = False
            if (
                route is not None
                and route.assignment.uid == flow_uid
                and route.assignment.revision == revision
            ):
                removed_active = route.active
                self._route = None
                self._retire(flow_uid, revision)
                if removed_active:
                    self._publish_status(route, InactiveReason.REVOKED)
            else:
                self._retire(flow_uid, revision)
            return removed_active

    def route_health(self) -> tuple[DestinationRouteHealth, ...]:
        """Report the active route for the next poll (spec §8.2).

        Expires a due route first, so an elapsed grant is never reported.  A
        dormant route (after ``begin_session``) is not reported: it belongs to
        the previous session.  Counts are per route revision.  The returned
        models are the poll wire shape; ``last_valid_sample_age_ms`` is on this
        agent's own monotonic clock and ``None`` before the first accepted
        sample.
        """

        with self._lock:
            now = self._clock.monotonic()
            self._expire_due(now)
            route = self._route
            if route is None or not route.active:
                return ()
            age_ms = (
                None
                if route.last_accepted_monotonic is None
                else max(0, int((now - route.last_accepted_monotonic) * 1000))
            )
            return (
                DestinationRouteHealth(
                    uid=route.assignment.uid,
                    revision=route.assignment.revision,
                    role="destination",
                    accepted_count=route.accepted_count,
                    last_valid_sample_age_ms=age_ms,
                ),
            )

    def sweep(self, now: float | None = None) -> bool:
        """Expire the current route if its monotonic deadline has elapsed."""

        with self._lock:
            current = (
                self._clock.monotonic()
                if now is None
                else _finite_number(now, "now")
            )
            return self._expire_due(current)

    def accept(self, topic: object, payload: object) -> AcceptanceResult:
        """Validate one candidate ingress message and publish accepted input."""

        with self._lock:
            if not isinstance(topic, str) or not isinstance(
                payload, (bytes, bytearray, memoryview)
            ):
                return AcceptanceResult(False, AcceptanceReason.INVALID_MESSAGE)
            raw = bytes(payload)
            if len(raw) > MAX_PAYLOAD_BYTES:
                return AcceptanceResult(False, AcceptanceReason.PAYLOAD_TOO_LARGE)

            now = self._clock.monotonic()
            expired_now = self._expire_due(now)
            route = self._route
            if route is None or not route.active:
                reason = (
                    AcceptanceReason.LEASE_EXPIRED
                    if expired_now
                    else AcceptanceReason.NO_ACTIVE_ASSIGNMENT
                )
                return AcceptanceResult(False, reason)

            assignment = route.assignment
            if topic != assignment.ingress_topic:
                return AcceptanceResult(False, AcceptanceReason.TOPIC_MISMATCH)

            envelope = _parse_envelope(raw)
            if envelope is None:
                return AcceptanceResult(False, AcceptanceReason.INVALID_PAYLOAD)
            observation = envelope.observation

            if envelope.flow_uid != assignment.uid:
                return AcceptanceResult(False, AcceptanceReason.FLOW_MISMATCH)
            if envelope.assignment_revision != assignment.revision:
                return AcceptanceResult(False, AcceptanceReason.REVISION_MISMATCH)
            if (
                envelope.target_domain != assignment.target_domain
                or envelope.target_slot != assignment.target_slot
            ):
                return AcceptanceResult(False, AcceptanceReason.TARGET_MISMATCH)
            if (
                observation.domain_id != assignment.source_domain
                or observation.resource_id != assignment.source_resource
            ):
                return AcceptanceResult(False, AcceptanceReason.SOURCE_MISMATCH)
            if observation.schema_ != assignment.schema_:
                return AcceptanceResult(False, AcceptanceReason.SCHEMA_MISMATCH)

            utc_now = self._clock.utc_now()
            if observation.observed_at - utc_now > timedelta(
                seconds=MAX_FUTURE_SOURCE_SECONDS
            ):
                return AcceptanceResult(False, AcceptanceReason.FUTURE_OBSERVATION)
            if utc_now - observation.observed_at > timedelta(
                seconds=assignment.max_age_seconds
            ):
                return AcceptanceResult(False, AcceptanceReason.STALE_OBSERVATION)

            key = (observation.resource_id, observation.boot_id)
            prior = route.dedup.get(key)
            if prior is not None:
                if observation.sequence == prior:
                    return AcceptanceResult(
                        False, AcceptanceReason.DUPLICATE_SEQUENCE
                    )
                if observation.sequence < prior:
                    return AcceptanceResult(
                        False, AcceptanceReason.OUT_OF_ORDER_SEQUENCE
                    )

            self._publisher.publish(self._input_topic, raw, qos=1, retain=False)
            if prior is not None:
                route.dedup.move_to_end(key)
            route.dedup[key] = observation.sequence
            while len(route.dedup) > self._max_tracked_boots:
                route.dedup.popitem(last=False)
            route.accepted_count += 1
            route.last_accepted_monotonic = now
            return AcceptanceResult(True, AcceptanceReason.ACCEPTED)

    def _expire_due(self, now: float) -> bool:
        route = self._route
        if route is None or now < route.deadline:
            return False
        was_active = route.active
        self._route = None
        self._retire(route.assignment.uid, route.assignment.revision)
        if was_active:
            self._publish_status(route, InactiveReason.EXPIRED)
        return was_active

    def _retire(self, uid: str, revision: int) -> None:
        previous = self._retired.get(uid)
        if previous is not None:
            self._retired.move_to_end(uid)
            if revision > previous:
                self._retired[uid] = revision
            return
        self._retired[uid] = revision
        while len(self._retired) > self._max_tombstoned_flows:
            self._retired.popitem(last=False)

    def _publish_status(self, route: _RouteState, reason: InactiveReason) -> None:
        payload = json.dumps(
            {
                "flow_uid": route.assignment.uid,
                "assignment_revision": route.assignment.revision,
                "active": False,
                "reason": reason.value,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        self._publisher.publish(self._status_topic, payload, qos=1, retain=False)
