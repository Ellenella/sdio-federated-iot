"""Unit tests for the destination authorization boundary."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest

from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.models import Assignment
from sdio_federated_iot.common.topics import local_observation, peer_ingress
from sdio_federated_iot.domain.input_mapper import (
    AcceptanceReason,
    DestinationMapper,
    InactiveReason,
    InstallOutcome,
    MAX_PAYLOAD_BYTES,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"
START_UTC = datetime(2026, 12, 15, 15, 0, 0, tzinfo=timezone.utc)
SESSION_1 = UUID("11111111-1111-4111-8111-111111111111")
SESSION_2 = UUID("22222222-2222-4222-8222-222222222222")
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"
OTHER_UID = "b3c95c21-6ea4-4fa2-b38c-142b78132968"
BOOT_1 = "b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce"
BOOT_2 = "c7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce"
BOOT_3 = "d7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce"


@dataclass(frozen=True)
class PublishedMessage:
    topic: str
    payload: bytes
    qos: int
    retain: bool


class FakePublisher:
    def __init__(self) -> None:
        self.messages: list[PublishedMessage] = []

    def publish(
        self,
        topic: str,
        payload: bytes,
        *,
        qos: int,
        retain: bool,
    ) -> None:
        self.messages.append(PublishedMessage(topic, payload, qos, retain))

    @property
    def input_messages(self) -> list[PublishedMessage]:
        return [m for m in self.messages if not m.topic.endswith("/status")]

    @property
    def status_messages(self) -> list[PublishedMessage]:
        return [m for m in self.messages if m.topic.endswith("/status")]


class BlockingInputPublisher(FakePublisher):
    def __init__(self) -> None:
        super().__init__()
        self.input_publish_started = threading.Event()
        self.release_input_publish = threading.Event()
        self._block_next_input = True

    def publish(
        self,
        topic: str,
        payload: bytes,
        *,
        qos: int,
        retain: bool,
    ) -> None:
        if self._block_next_input and not topic.endswith("/status"):
            self._block_next_input = False
            self.input_publish_started.set()
            assert self.release_input_publish.wait(timeout=5)
        super().publish(topic, payload, qos=qos, retain=retain)


def load_assignment_data() -> dict:
    return json.loads(
        (FIXTURE_DIR / "assignment.destination.valid.json").read_text(
            encoding="utf-8"
        )
    )


def make_assignment(
    *,
    uid: str = UID,
    revision: int = 1,
    role: str = "destination",
    source_domain: str = "intersection-b",
    source_resource: str = "sensor-b",
    target_domain: str = "intersection-a",
    target_slot: str = "upstream-traffic",
    lease_seconds: int = 9,
    max_age_seconds: int = 5,
    generation: int = 1,
) -> Assignment:
    data = load_assignment_data()
    data.update(
        uid=uid,
        revision=revision,
        role=role,
        generation=generation,
        source_domain=source_domain,
        source_resource=source_resource,
        target_domain=target_domain,
        target_slot=target_slot,
        max_age_seconds=max_age_seconds,
        lease_seconds=lease_seconds,
    )
    data["source_topic"] = local_observation(source_domain, source_resource)
    data["ingress_topic"] = peer_ingress(
        target_domain, source_domain, uid, revision
    )
    return Assignment.model_validate_json(json.dumps(data))


def utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def envelope_data(
    *,
    observed_at: datetime = START_UTC,
    sequence: int = 1042,
    boot_id: str = BOOT_1,
    vehicle_count: int = 25,
) -> dict:
    data = json.loads(
        (FIXTURE_DIR / "route_envelope.valid.json").read_text(encoding="utf-8")
    )
    observation = data["observation"]
    observation["observed_at"] = utc_text(observed_at)
    observation["sequence"] = sequence
    observation["boot_id"] = boot_id
    observation["vehicle_count"] = vehicle_count
    observation["traffic_density"] = (
        "LOW" if vehicle_count <= 9 else "MEDIUM" if vehicle_count <= 19 else "HIGH"
    )
    return data


def payload_bytes(**kwargs) -> bytes:
    return json.dumps(
        envelope_data(**kwargs), separators=(",", ":")
    ).encode("utf-8")


def make_mapper(
    *,
    clock: FakeClock | None = None,
    max_tracked_boots: int = 64,
    max_tombstoned_flows: int = 256,
) -> tuple[DestinationMapper, FakeClock, FakePublisher]:
    active_clock = (
        clock
        if clock is not None
        else FakeClock(monotonic=100.0, utc=START_UTC)
    )
    publisher = FakePublisher()
    mapper = DestinationMapper(
        domain_id="intersection-a",
        target_slot="upstream-traffic",
        controller_id="controller-a",
        clock=active_clock,
        publisher=publisher,
        max_tracked_boots=max_tracked_boots,
        max_tombstoned_flows=max_tombstoned_flows,
    )
    return mapper, active_clock, publisher


def install(
    mapper: DestinationMapper,
    clock: FakeClock,
    assignment: Assignment | None = None,
    *,
    session_id: UUID = SESSION_1,
    poll_start: float | None = None,
) -> InstallOutcome:
    poll = clock.monotonic() if poll_start is None else poll_start
    result = mapper.install_destination(
        assignment if assignment is not None else make_assignment(),
        session_id=session_id,
        poll_started_monotonic=poll,
    )
    return result.outcome


def status_json(message: PublishedMessage) -> dict:
    return json.loads(message.payload.decode("utf-8"))


def test_valid_exact_ingress_publishes_wrapper_unchanged() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    raw = payload_bytes()

    decision = mapper.accept(make_assignment().ingress_topic, raw)

    assert decision.accepted is True
    assert decision.reason is AcceptanceReason.ACCEPTED
    assert len(publisher.messages) == 1
    published = publisher.messages[0]
    assert published.topic == mapper.input_topic
    assert published.topic == (
        "domains/intersection-a/controllers/controller-a/inputs/upstream-traffic"
    )
    assert published.payload == raw
    assert published.qos == 1
    assert published.retain is False
    assert mapper.active_assignment == make_assignment()
    assert mapper.deadline_monotonic == 109.0


@pytest.mark.parametrize(
    "topic",
    [
        "domains/intersection-a/federation/ingress/intersection-b",
        "domains/intersection-a/federation/ingress/intersection-b/#",
        "domains/intersection-a/federation/ingress/intersection-b/+",
        "domains/intersection-a/federation/ingress/intersection-b/a3c95c21-6ea4-4fa2-b38c-142b78132968",
        "domains/intersection-a/federation/ingress/intersection-b/a3c95c21-6ea4-4fa2-b38c-142b78132968/1/extra",
        "domains/intersection-a/federation/ingress/intersection-b/a3c95c21-6ea4-4fa2-b38c-142b78132968/2",
        "domains/intersection-a/controllers/controller-a/inputs/upstream-traffic",
        "domains/intersection-a/federation/ingress/intersection-b/a3c95c21-6ea4-4fa2-b38c-142b78132968/1\x00",
    ],
)
def test_wrong_topic_prefix_or_wildcard_is_rejected(topic: str) -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED

    decision = mapper.accept(topic, payload_bytes())

    assert decision.accepted is False
    assert decision.reason is AcceptanceReason.TOPIC_MISMATCH
    assert publisher.messages == []


def test_wrong_envelope_fields_are_rejected_without_publication() -> None:
    mapper, clock, publisher = make_mapper()
    assignment = make_assignment()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    exact_topic = assignment.ingress_topic

    def decide_with(data: dict):
        return mapper.accept(
            exact_topic, json.dumps(data, separators=(",", ":")).encode("utf-8")
        )

    data = envelope_data()
    data["flow_uid"] = OTHER_UID
    assert decide_with(data).reason is AcceptanceReason.FLOW_MISMATCH

    data = envelope_data()
    data["assignment_revision"] = 2
    assert decide_with(data).reason is AcceptanceReason.REVISION_MISMATCH

    data = envelope_data()
    data["target_slot"] = "other-slot"
    assert decide_with(data).reason is AcceptanceReason.TARGET_MISMATCH

    data = envelope_data()
    data["target_domain"] = "intersection-b"
    data["observation"]["domain_id"] = "intersection-a"
    assert decide_with(data).reason is AcceptanceReason.TARGET_MISMATCH

    data = envelope_data()
    data["observation"]["resource_id"] = "sensor-a"
    assert decide_with(data).reason is AcceptanceReason.SOURCE_MISMATCH

    data = envelope_data()
    data["observation"]["domain_id"] = "intersection-a"
    assert decide_with(data).reason is AcceptanceReason.INVALID_PAYLOAD

    data = envelope_data()
    data["observation"]["schema"] = "traffic.observation.v2"
    assert decide_with(data).reason is AcceptanceReason.INVALID_PAYLOAD

    assert publisher.messages == []
    assert mapper.active_assignment == assignment


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"not json",
        b"\xff\xfe\xfd",
        b"[]",
        b"{}",
        b'{"flow_uid":"a3c95c21-6ea4-4fa2-b38c-142b78132968"}',
    ],
)
def test_malformed_or_incomplete_payloads_are_rejected(raw: bytes) -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED

    decision = mapper.accept(make_assignment().ingress_topic, raw)

    assert decision.accepted is False
    assert decision.reason is AcceptanceReason.INVALID_PAYLOAD
    assert publisher.messages == []


def test_extra_fields_strict_types_and_duplicate_keys_are_rejected() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    topic = make_assignment().ingress_topic

    extra_top = envelope_data()
    extra_top["extra"] = 1
    extra_observation = envelope_data()
    extra_observation["observation"]["extra"] = 1
    strict_type = envelope_data()
    strict_type["observation"]["sequence"] = "1042"
    strict_bool = envelope_data()
    strict_bool["observation"]["vehicle_count"] = True
    strict_float = envelope_data()
    strict_float["observation"]["vehicle_count"] = 25.0
    mismatch_density = envelope_data()
    mismatch_density["observation"]["traffic_density"] = "LOW"

    for data in (
        extra_top,
        extra_observation,
        strict_type,
        strict_bool,
        strict_float,
        mismatch_density,
    ):
        decision = mapper.accept(
            topic, json.dumps(data, separators=(",", ":")).encode("utf-8")
        )
        assert decision.accepted is False
        assert decision.reason is AcceptanceReason.INVALID_PAYLOAD

    duplicate = (
        '{"flow_uid":"' + UID + '","flow_uid":"' + UID + '",'
        '"assignment_revision":1,"target_domain":"intersection-a",'
        '"target_slot":"upstream-traffic","observation":'
        + json.dumps(envelope_data()["observation"], separators=(",", ":"))
        + "}"
    ).encode("utf-8")
    decision = mapper.accept(topic, duplicate)
    assert decision.accepted is False
    assert decision.reason is AcceptanceReason.INVALID_PAYLOAD

    nan_payload = (
        '{"flow_uid":"' + UID + '","assignment_revision":NaN,'
        '"target_domain":"intersection-a","target_slot":"upstream-traffic",'
        '"observation":'
        + json.dumps(envelope_data()["observation"], separators=(",", ":"))
        + "}"
    ).encode("utf-8")
    decision = mapper.accept(topic, nan_payload)
    assert decision.accepted is False
    assert decision.reason is AcceptanceReason.INVALID_PAYLOAD
    assert publisher.messages == []


def test_payload_size_limit_is_enforced_before_parsing() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    topic = make_assignment().ingress_topic
    compact = payload_bytes()
    exact = compact + b" " * (MAX_PAYLOAD_BYTES - len(compact))
    oversized = compact + b" " * (MAX_PAYLOAD_BYTES - len(compact) + 1)

    accepted = mapper.accept(topic, exact)
    assert accepted.accepted is True
    assert publisher.input_messages[0].payload == exact

    rejected = mapper.accept(topic, oversized)
    assert rejected.accepted is False
    assert rejected.reason is AcceptanceReason.PAYLOAD_TOO_LARGE
    assert len(publisher.input_messages) == 1


def test_deadline_uses_poll_start_not_reply_arrival_or_data() -> None:
    mapper, clock, publisher = make_mapper()
    clock.advance(2.0)
    assert (
        install(mapper, clock, poll_start=100.0) is InstallOutcome.INSTALLED
    )
    assert mapper.deadline_monotonic == 109.0

    clock.advance(6.0)
    assert clock.monotonic() == 108.0
    accepted = mapper.accept(
        make_assignment().ingress_topic,
        payload_bytes(observed_at=clock.utc_now()),
    )
    assert accepted.accepted is True
    assert mapper.deadline_monotonic == 109.0

    clock.advance(1.0)
    assert clock.monotonic() == 109.0
    expired = mapper.accept(
        make_assignment().ingress_topic, payload_bytes(sequence=1043)
    )
    assert expired.accepted is False
    assert expired.reason is AcceptanceReason.LEASE_EXPIRED
    assert mapper.active_assignment is None
    assert len(publisher.input_messages) == 1
    statuses = publisher.status_messages
    assert len(statuses) == 1
    assert statuses[0].topic == mapper.status_topic
    assert statuses[0].qos == 1
    assert statuses[0].retain is False
    assert status_json(statuses[0]) == {
        "flow_uid": UID,
        "assignment_revision": 1,
        "active": False,
        "reason": "Expired",
    }


def test_sweep_expires_at_exact_monotonic_boundary() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED

    clock.advance(8.999)
    assert mapper.sweep() is False
    assert mapper.active_assignment is not None
    assert publisher.messages == []

    clock.advance(0.001)
    assert clock.monotonic() == 109.0
    assert mapper.sweep() is True
    assert mapper.active_assignment is None
    assert mapper.deadline_monotonic is None
    assert len(publisher.status_messages) == 1
    assert status_json(publisher.status_messages[0])["reason"] == "Expired"
    assert mapper.sweep() is False
    assert len(publisher.status_messages) == 1


def test_already_expired_or_future_poll_reply_is_rejected() -> None:
    mapper, clock, publisher = make_mapper()
    clock.advance(100.0)
    late = mapper.install_destination(
        make_assignment(),
        session_id=SESSION_1,
        poll_started_monotonic=100.0,
    )
    assert late.outcome is InstallOutcome.LEASE_EXPIRED
    assert late.accepted is False
    assert mapper.active_assignment is None
    assert publisher.messages == []

    future = mapper.install_destination(
        make_assignment(),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic() + 0.1,
    )
    assert future.outcome is InstallOutcome.INVALID_POLL_START
    assert mapper.active_assignment is None

    assert install(mapper, clock) is InstallOutcome.INSTALLED
    assert mapper.deadline_monotonic == 209.0
    delayed = mapper.install_destination(
        make_assignment(),
        session_id=SESSION_1,
        poll_started_monotonic=100.0,
    )
    assert delayed.outcome is InstallOutcome.LEASE_EXPIRED
    assert mapper.deadline_monotonic == 209.0
    assert mapper.active_assignment == make_assignment()


def test_renewal_extends_deadline_and_preserves_deduplication() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    topic = make_assignment().ingress_topic
    first = payload_bytes(sequence=1042)
    assert mapper.accept(topic, first).accepted is True

    clock.advance(3.0)
    renewal = mapper.install_destination(
        make_assignment(generation=2),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert renewal.outcome is InstallOutcome.RENEWED
    assert renewal.accepted is True
    assert mapper.deadline_monotonic == 112.0

    duplicate = mapper.accept(topic, first)
    assert duplicate.accepted is False
    assert duplicate.reason is AcceptanceReason.DUPLICATE_SEQUENCE
    assert len(publisher.input_messages) == 1

    clock.advance(1.0)
    newer = mapper.accept(topic, payload_bytes(sequence=1043))
    assert newer.accepted is True
    assert len(publisher.input_messages) == 2

    older_poll = mapper.install_destination(
        make_assignment(),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic() - 5.0,
    )
    assert older_poll.outcome is InstallOutcome.RENEWED
    assert mapper.deadline_monotonic == 112.0


def test_renewal_with_changed_route_definition_is_rejected() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    altered_data = load_assignment_data()
    altered_data["peer_endpoint"] = {"host": "other.lab", "port": 8883}
    changed = Assignment.model_validate_json(json.dumps(altered_data))

    result = mapper.install_destination(
        changed,
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )

    assert result.outcome is InstallOutcome.INVALID_ASSIGNMENT
    assert mapper.active_assignment == make_assignment()
    assert publisher.messages == []


def test_source_freshness_boundaries_use_injected_utc_clock() -> None:
    mapper, clock, publisher = make_mapper()
    assignment = make_assignment(max_age_seconds=5)
    assert install(mapper, clock, assignment) is InstallOutcome.INSTALLED
    topic = assignment.ingress_topic

    at_max_age = mapper.accept(
        topic,
        payload_bytes(
            observed_at=START_UTC - timedelta(seconds=5), sequence=1
        ),
    )
    assert at_max_age.accepted is True

    too_old = mapper.accept(
        topic,
        payload_bytes(
            observed_at=START_UTC - timedelta(seconds=5, microseconds=1),
            sequence=2,
        ),
    )
    assert too_old.accepted is False
    assert too_old.reason is AcceptanceReason.STALE_OBSERVATION

    at_future_limit = mapper.accept(
        topic,
        payload_bytes(observed_at=START_UTC + timedelta(seconds=1), sequence=2),
    )
    assert at_future_limit.accepted is True

    too_far_future = mapper.accept(
        topic,
        payload_bytes(
            observed_at=START_UTC + timedelta(seconds=1, microseconds=1),
            sequence=3,
        ),
    )
    assert too_far_future.accepted is False
    assert too_far_future.reason is AcceptanceReason.FUTURE_OBSERVATION

    clock.advance(6.0)
    delayed_old = mapper.accept(
        topic,
        payload_bytes(observed_at=START_UTC, sequence=3),
    )
    assert delayed_old.accepted is False
    assert delayed_old.reason is AcceptanceReason.STALE_OBSERVATION
    assert len(publisher.input_messages) == 2
    assert publisher.status_messages == []


def test_deduplication_rejects_equal_or_older_and_bounds_boot_map() -> None:
    mapper, clock, publisher = make_mapper(max_tracked_boots=2)
    assignment = make_assignment()
    assert install(mapper, clock, assignment) is InstallOutcome.INSTALLED
    topic = assignment.ingress_topic

    def send(boot: str, sequence: int):
        return mapper.accept(
            topic, payload_bytes(boot_id=boot, sequence=sequence)
        )

    assert send(BOOT_1, 5).accepted is True
    duplicate = send(BOOT_1, 5)
    assert duplicate.reason is AcceptanceReason.DUPLICATE_SEQUENCE
    older = send(BOOT_1, 4)
    assert older.reason is AcceptanceReason.OUT_OF_ORDER_SEQUENCE
    assert send(BOOT_2, 5).accepted is True
    assert send(BOOT_1, 6).accepted is True

    assert send(BOOT_3, 5).accepted is True
    assert send(BOOT_1, 6).reason is AcceptanceReason.DUPLICATE_SEQUENCE
    assert send(BOOT_2, 5).accepted is True
    assert send(BOOT_1, 7).accepted is True
    assert len(publisher.input_messages) == 6


def test_new_boot_sequence_can_start_lower() -> None:
    mapper, clock, publisher = make_mapper()
    topic = make_assignment().ingress_topic
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    assert mapper.accept(topic, payload_bytes(boot_id=BOOT_1, sequence=50)).accepted
    assert mapper.accept(topic, payload_bytes(boot_id=BOOT_2, sequence=0)).accepted
    assert len(publisher.input_messages) == 2


def test_revoke_blocks_late_messages_publishes_status_and_retires_revision() -> None:
    mapper, clock, publisher = make_mapper()
    assignment = make_assignment()
    assert install(mapper, clock, assignment) is InstallOutcome.INSTALLED
    assert mapper.accept(assignment.ingress_topic, payload_bytes()).accepted is True

    assert mapper.revoke(UID, 1) is True
    assert mapper.active_assignment is None
    assert len(publisher.status_messages) == 1
    status = publisher.status_messages[0]
    assert status.topic == mapper.status_topic
    assert status.qos == 1
    assert status.retain is False
    assert status_json(status) == {
        "flow_uid": UID,
        "assignment_revision": 1,
        "active": False,
        "reason": "Revoked",
    }

    late = mapper.accept(assignment.ingress_topic, payload_bytes(sequence=1043))
    assert late.accepted is False
    assert late.reason is AcceptanceReason.NO_ACTIVE_ASSIGNMENT
    assert len(publisher.input_messages) == 1
    assert mapper.revoke(UID, 1) is False
    assert len(publisher.status_messages) == 1

    old_revision = make_assignment(revision=1)
    assert (
        install(mapper, clock, old_revision) is InstallOutcome.STALE_REVISION
    )

    new_assignment = make_assignment(revision=2)
    assert install(mapper, clock, new_assignment) is InstallOutcome.INSTALLED
    new_data = envelope_data(sequence=1044)
    new_data["assignment_revision"] = 2
    new_raw = json.dumps(new_data, separators=(",", ":")).encode("utf-8")
    assert mapper.accept(new_assignment.ingress_topic, new_raw).accepted is True
    assert (
        mapper.accept(assignment.ingress_topic, payload_bytes(sequence=1045)).accepted
        is False
    )
    assert (
        install(mapper, clock, old_revision) is InstallOutcome.STALE_REVISION
    )
    assert mapper.revoke(UID, 9) is False
    assert mapper.active_assignment == new_assignment


def test_matching_revoke_only_affects_active_revision() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    assert mapper.revoke(OTHER_UID, 1) is False
    assert mapper.revoke(UID, 2) is False
    assert mapper.active_assignment == make_assignment()
    assert publisher.messages == []


def test_expiry_retires_revision_and_allows_fresh_revision() -> None:
    mapper, clock, publisher = make_mapper()
    assert (
        install(mapper, clock, make_assignment(lease_seconds=2))
        is InstallOutcome.INSTALLED
    )
    clock.advance(2.0)

    assert mapper.sweep() is True
    assert mapper.active_assignment is None
    assert len(publisher.status_messages) == 1
    assert status_json(publisher.status_messages[0])["reason"] == "Expired"
    assert (
        install(mapper, clock, make_assignment(lease_seconds=2))
        is InstallOutcome.STALE_REVISION
    )
    assert (
        install(mapper, clock, make_assignment(revision=2, lease_seconds=2))
        is InstallOutcome.INSTALLED
    )
    assert mapper.active_assignment == make_assignment(
        revision=2, lease_seconds=2
    )


def test_slot_conflict_is_explicit_and_keeps_existing_route() -> None:
    mapper, clock, publisher = make_mapper()
    active = make_assignment()
    assert install(mapper, clock, active) is InstallOutcome.INSTALLED
    deadline = mapper.deadline_monotonic

    same_uid_new_revision = mapper.install_destination(
        make_assignment(revision=2),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert same_uid_new_revision.outcome is InstallOutcome.SLOT_CONFLICT
    assert mapper.active_assignment == active
    assert mapper.deadline_monotonic == deadline

    other_flow = mapper.install_destination(
        make_assignment(uid=OTHER_UID),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert other_flow.outcome is InstallOutcome.SLOT_CONFLICT
    assert mapper.active_assignment == active
    assert publisher.messages == []

    assert mapper.accept(active.ingress_topic, payload_bytes()).accepted is True
    assert mapper.revoke(UID, 1) is True
    assert (
        install(mapper, clock, make_assignment(uid=OTHER_UID))
        is InstallOutcome.INSTALLED
    )


def test_session_change_invalidates_active_grant_and_preserves_same_revision_dedupe() -> None:
    mapper, clock, publisher = make_mapper()
    assignment = make_assignment()
    assert install(mapper, clock, assignment) is InstallOutcome.INSTALLED
    assert mapper.current_session_id == SESSION_1
    assert mapper.accept(assignment.ingress_topic, payload_bytes()).accepted is True

    mapper.begin_session(SESSION_2)
    assert mapper.current_session_id == SESSION_2
    assert mapper.active_assignment is None
    assert len(publisher.status_messages) == 1
    assert status_json(publisher.status_messages[0]) == {
        "flow_uid": UID,
        "assignment_revision": 1,
        "active": False,
        "reason": "SessionChanged",
    }
    assert (
        mapper.accept(assignment.ingress_topic, payload_bytes()).reason
        is AcceptanceReason.NO_ACTIVE_ASSIGNMENT
    )

    stale = mapper.install_destination(
        assignment,
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert stale.outcome is InstallOutcome.STALE_SESSION
    assert mapper.active_assignment is None

    renewed = mapper.install_destination(
        assignment,
        session_id=SESSION_2,
        poll_started_monotonic=clock.monotonic(),
    )
    assert renewed.outcome is InstallOutcome.RENEWED
    assert mapper.active_assignment == assignment
    duplicate = mapper.accept(assignment.ingress_topic, payload_bytes())
    assert duplicate.reason is AcceptanceReason.DUPLICATE_SEQUENCE
    newer = mapper.accept(
        assignment.ingress_topic, payload_bytes(sequence=1043)
    )
    assert newer.accepted is True
    assert len(publisher.input_messages) == 2
    assert len(publisher.status_messages) == 1


def test_new_session_with_different_route_retires_dormant_revision() -> None:
    mapper, clock, publisher = make_mapper()
    assert install(mapper, clock, make_assignment()) is InstallOutcome.INSTALLED
    mapper.begin_session(SESSION_2)
    new_assignment = make_assignment(revision=2)
    result = mapper.install_destination(
        new_assignment,
        session_id=SESSION_2,
        poll_started_monotonic=clock.monotonic(),
    )
    assert result.outcome is InstallOutcome.INSTALLED
    assert mapper.active_assignment == new_assignment
    stale = mapper.install_destination(
        make_assignment(revision=1),
        session_id=SESSION_2,
        poll_started_monotonic=clock.monotonic(),
    )
    assert stale.outcome is InstallOutcome.STALE_REVISION


def test_dormant_revision_expires_without_duplicate_status() -> None:
    mapper, clock, publisher = make_mapper()
    assert (
        install(mapper, clock, make_assignment(lease_seconds=1))
        is InstallOutcome.INSTALLED
    )
    mapper.begin_session(SESSION_2)
    assert len(publisher.status_messages) == 1
    clock.advance(1.0)
    assert mapper.sweep() is False
    assert len(publisher.status_messages) == 1
    stale = mapper.install_destination(
        make_assignment(lease_seconds=1),
        session_id=SESSION_2,
        poll_started_monotonic=clock.monotonic(),
    )
    assert stale.outcome is InstallOutcome.STALE_REVISION


def test_invalid_assignments_are_rejected_before_binding_session() -> None:
    mapper, clock, publisher = make_mapper()
    bad_assignments = [
        make_assignment(role="source"),
        make_assignment(target_slot="other-slot"),
        make_assignment(
            source_domain="intersection-a",
            source_resource="sensor-a",
            target_domain="intersection-b",
        ),
    ]
    for bad in bad_assignments:
        result = mapper.install_destination(
            bad,
            session_id=SESSION_1,
            poll_started_monotonic=clock.monotonic(),
        )
        assert result.outcome is InstallOutcome.INVALID_ASSIGNMENT
    assert mapper.current_session_id is None
    assert mapper.active_assignment is None
    assert publisher.messages == []

    with pytest.raises(TypeError):
        mapper.install_destination("bad", session_id=SESSION_1, poll_started_monotonic=100.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        mapper.install_destination(make_assignment(), session_id="session", poll_started_monotonic=100.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        mapper.install_destination(
            make_assignment(), session_id=SESSION_1, poll_started_monotonic=float("nan")
        )
    with pytest.raises(TypeError):
        mapper.begin_session("session")  # type: ignore[arg-type]


def test_argument_validation_for_revoke_sweep_accept_and_bounds() -> None:
    mapper, clock, publisher = make_mapper()
    with pytest.raises(ValueError):
        mapper.revoke("uid/with/slash", 1)
    with pytest.raises(ValueError):
        mapper.revoke(UID, 0)
    with pytest.raises(ValueError):
        mapper.revoke(UID, True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        mapper.sweep(float("inf"))
    with pytest.raises(ValueError):
        mapper.sweep(True)  # type: ignore[arg-type]

    non_bytes = mapper.accept(make_assignment().ingress_topic, "text")
    assert non_bytes.reason is AcceptanceReason.INVALID_MESSAGE
    non_topic = mapper.accept(123, payload_bytes())
    assert non_topic.reason is AcceptanceReason.INVALID_MESSAGE
    assert publisher.messages == []

    with pytest.raises(ValueError):
        DestinationMapper(
            domain_id="intersection-a",
            target_slot="upstream-traffic",
            clock=clock,
            publisher=publisher,
            max_tracked_boots=0,
        )
    with pytest.raises(ValueError):
        DestinationMapper(
            domain_id="intersection-a",
            target_slot="upstream-traffic",
            clock=clock,
            publisher=publisher,
            max_tombstoned_flows=0,
        )
    with pytest.raises(TypeError):
        DestinationMapper(
            domain_id="intersection-a",
            target_slot="upstream-traffic",
            clock="clock",  # type: ignore[arg-type]
            publisher=publisher,
        )
    with pytest.raises(TypeError):
        DestinationMapper(
            domain_id="intersection-a",
            target_slot="upstream-traffic",
            clock=clock,
            publisher="publisher",  # type: ignore[arg-type]
        )


def test_retired_revision_high_water_and_tombstone_bound() -> None:
    mapper, clock, publisher = make_mapper(max_tombstoned_flows=2)
    assert mapper.revoke(UID, 5) is False
    stale = mapper.install_destination(
        make_assignment(revision=5),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert stale.outcome is InstallOutcome.STALE_REVISION
    lower = mapper.install_destination(
        make_assignment(revision=4),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert lower.outcome is InstallOutcome.STALE_REVISION
    fresh = mapper.install_destination(
        make_assignment(revision=6),
        session_id=SESSION_1,
        poll_started_monotonic=clock.monotonic(),
    )
    assert fresh.outcome is InstallOutcome.INSTALLED

    bounded_mapper, bounded_clock, _ = make_mapper(max_tombstoned_flows=1)
    assert bounded_mapper.revoke(UID, 1) is False
    assert bounded_mapper.revoke(OTHER_UID, 1) is False
    assert (
        install(
            bounded_mapper,
            bounded_clock,
            make_assignment(uid=UID, revision=1),
        )
        is InstallOutcome.INSTALLED
    )


def test_accept_and_revoke_are_serialized() -> None:
    clock = FakeClock(monotonic=100.0, utc=START_UTC)
    publisher = BlockingInputPublisher()
    mapper = DestinationMapper(
        domain_id="intersection-a",
        target_slot="upstream-traffic",
        controller_id="controller-a",
        clock=clock,
        publisher=publisher,
    )
    assignment = make_assignment()
    assert (
        mapper.install_destination(
            assignment,
            session_id=SESSION_1,
            poll_started_monotonic=clock.monotonic(),
        ).outcome
        is InstallOutcome.INSTALLED
    )

    accept_results = []
    accept_thread = threading.Thread(
        target=lambda: accept_results.append(
            mapper.accept(assignment.ingress_topic, payload_bytes())
        )
    )
    revoke_results = []
    revoke_started = threading.Event()
    revoke_done = threading.Event()

    def do_revoke() -> None:
        revoke_started.set()
        revoke_results.append(mapper.revoke(UID, 1))
        revoke_done.set()

    accept_thread.start()
    assert publisher.input_publish_started.wait(timeout=5)
    revoke_thread = threading.Thread(target=do_revoke)
    revoke_thread.start()
    assert revoke_started.wait(timeout=5)
    assert revoke_done.wait(timeout=0.05) is False
    assert publisher.messages == []

    publisher.release_input_publish.set()
    accept_thread.join(timeout=5)
    revoke_thread.join(timeout=5)

    assert accept_results[0].accepted is True
    assert revoke_results == [True]
    assert [message.topic for message in publisher.messages] == [
        mapper.input_topic,
        mapper.status_topic,
    ]


# --- route_health (spec §8.2 destination poll report) ---------------------


def test_route_health_is_empty_without_an_active_route() -> None:
    mapper, _clock, _publisher = make_mapper()
    assert mapper.route_health() == ()


def test_route_health_reports_counts_and_monotonic_age() -> None:
    mapper, clock, _publisher = make_mapper()
    assignment = make_assignment()
    assert install(mapper, clock, assignment) is InstallOutcome.INSTALLED

    (fresh,) = mapper.route_health()
    assert fresh.uid == UID
    assert fresh.revision == 1
    assert fresh.role == "destination"
    assert fresh.accepted_count == 0
    assert fresh.last_valid_sample_age_ms is None

    assert mapper.accept(assignment.ingress_topic, payload_bytes(sequence=1)).accepted
    clock.advance(0.25)
    assert mapper.accept(assignment.ingress_topic, payload_bytes(sequence=2)).accepted
    # Rejected samples (duplicate, wrong topic) must not count or reset age.
    assert not mapper.accept(assignment.ingress_topic, payload_bytes(sequence=2)).accepted
    assert not mapper.accept("domains/intersection-a/other", payload_bytes(sequence=3)).accepted
    clock.advance(1.5)

    (health,) = mapper.route_health()
    assert health.accepted_count == 2
    assert health.last_valid_sample_age_ms == 1500


def test_route_health_survives_same_revision_renewal() -> None:
    mapper, clock, _publisher = make_mapper()
    assignment = make_assignment()
    assert install(mapper, clock, assignment) is InstallOutcome.INSTALLED
    assert mapper.accept(assignment.ingress_topic, payload_bytes(sequence=1)).accepted
    clock.advance(3.0)
    assert install(mapper, clock, make_assignment(generation=2)) is InstallOutcome.RENEWED
    (health,) = mapper.route_health()
    assert health.accepted_count == 1
    assert health.last_valid_sample_age_ms == 3000


def test_route_health_resets_for_a_fresh_revision_and_drops_expired_route() -> None:
    mapper, clock, publisher = make_mapper()
    first = make_assignment(revision=1, lease_seconds=2)
    assert install(mapper, clock, first) is InstallOutcome.INSTALLED
    assert mapper.accept(first.ingress_topic, payload_bytes(sequence=1)).accepted

    clock.advance(2.0)  # exactly at the poll-start deadline
    assert mapper.route_health() == ()
    assert status_json(publisher.status_messages[-1])["reason"] == "Expired"

    second = make_assignment(revision=2)
    assert install(mapper, clock, second) is InstallOutcome.INSTALLED
    (health,) = mapper.route_health()
    assert health.revision == 2
    assert health.accepted_count == 0
    assert health.last_valid_sample_age_ms is None


def test_route_health_hides_dormant_route_after_session_change() -> None:
    mapper, clock, _publisher = make_mapper()
    assert install(mapper, clock) is InstallOutcome.INSTALLED
    mapper.begin_session(SESSION_2)
    assert mapper.route_health() == ()
