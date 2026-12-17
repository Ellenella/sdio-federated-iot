"""In-memory destination-to-controller component tests.

These tests use ``FakeClock`` and an in-process fake publisher/local delivery
link.  They are NOT MQTT, WAMP, LAN, broker, two-host, or acceptance evidence.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.models import Assignment, RouteEnvelope
from sdio_federated_iot.domain.input_mapper import DestinationMapper, InstallOutcome
from sdio_federated_iot.domain.sensor import build_observation
from sdio_federated_iot.domain.traffic_controller import (
    ControllerMode,
    Decision,
    TimingLimits,
    TrafficController,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"
START_UTC = datetime(2026, 12, 15, 15, 0, 0, tzinfo=timezone.utc)
SESSION = UUID("11111111-1111-4111-8111-111111111111")
LOCAL_BOOT = UUID("e7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"


@dataclass(frozen=True)
class PublishedMessage:
    topic: str
    payload: bytes
    qos: int
    retain: bool


class LocalDeliveryPublisher:
    """Fake MQTT publication port that delivers locally to the controller."""

    def __init__(
        self,
        *,
        controller: TrafficController,
        input_topic: str,
        status_topic: str,
        deliver_status: bool = True,
    ) -> None:
        self.messages: list[PublishedMessage] = []
        self._controller = controller
        self._input_topic = input_topic
        self._status_topic = status_topic
        self._deliver_status = deliver_status

    def publish(
        self,
        topic: str,
        payload: bytes,
        *,
        qos: int,
        retain: bool,
    ) -> None:
        self.messages.append(PublishedMessage(topic, payload, qos, retain))
        if topic == self._input_topic:
            envelope = RouteEnvelope.model_validate_json(payload)
            self._controller.on_remote_input(envelope)
        elif topic == self._status_topic and self._deliver_status:
            status = json.loads(payload.decode("utf-8"))
            if status["active"] is False:
                self._controller.on_revoke(
                    status["flow_uid"], status["assignment_revision"]
                )

    @property
    def input_messages(self) -> list[PublishedMessage]:
        return [m for m in self.messages if m.topic == self._input_topic]

    @property
    def status_messages(self) -> list[PublishedMessage]:
        return [m for m in self.messages if m.topic == self._status_topic]


def load_json(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def load_assignment() -> Assignment:
    return Assignment.model_validate_json(
        json.dumps(load_json("assignment.destination.valid.json"))
    )


def make_pipeline(*, deliver_status: bool = True):
    clock = FakeClock(monotonic=100.0, utc=START_UTC)
    controller = TrafficController(
        domain_id="intersection-a",
        local_resource_id="sensor-a",
        remote_slot="upstream-traffic",
        clock=clock,
        limits=TimingLimits(),
    )
    controller.on_local(
        build_observation(
            domain_id="intersection-a",
            resource_id="sensor-a",
            boot_id=LOCAL_BOOT,
            sequence=0,
            observed_at=clock.utc_now(),
            vehicle_count=10,
        )
    )
    assignment = load_assignment()
    publisher = LocalDeliveryPublisher(
        controller=controller,
        input_topic="domains/intersection-a/controllers/controller-a/inputs/upstream-traffic",
        status_topic="domains/intersection-a/controllers/controller-a/inputs/upstream-traffic/status",
        deliver_status=deliver_status,
    )
    mapper = DestinationMapper(
        domain_id="intersection-a",
        target_slot="upstream-traffic",
        controller_id="controller-a",
        clock=clock,
        publisher=publisher,
    )
    installed = mapper.install_destination(
        assignment,
        session_id=SESSION,
        poll_started_monotonic=clock.monotonic(),
    )
    assert installed.outcome is InstallOutcome.INSTALLED
    return clock, controller, mapper, publisher


def test_in_memory_local_plus_remote_then_matching_revoke() -> None:
    clock, controller, mapper, publisher = make_pipeline()
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=12,
        mode=ControllerMode.LOCAL_ONLY,
    )
    assignment = load_assignment()
    raw = (FIXTURE_DIR / "route_envelope.valid.json").read_bytes()

    accepted = mapper.accept(assignment.ingress_topic, raw)
    assert accepted.accepted is True
    assert len(publisher.input_messages) == 1
    assert publisher.input_messages[0].topic == mapper.input_topic
    assert publisher.input_messages[0].payload == raw
    assert publisher.input_messages[0].qos == 1
    assert publisher.input_messages[0].retain is False
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=17,
        mode=ControllerMode.LOCAL_PLUS_REMOTE,
    )

    assert mapper.revoke(UID, 1) is True
    assert len(publisher.status_messages) == 1
    status = publisher.status_messages[0]
    assert status.topic == mapper.status_topic
    assert status.qos == 1
    assert status.retain is False
    assert json.loads(status.payload.decode("utf-8")) == {
        "flow_uid": UID,
        "assignment_revision": 1,
        "active": False,
        "reason": "Revoked",
    }
    assert controller.remote_reading is None
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=12,
        mode=ControllerMode.LOCAL_ONLY,
    )


def test_in_memory_missed_revoke_falls_back_at_controller_timeout() -> None:
    clock, controller, mapper, publisher = make_pipeline(deliver_status=False)
    assignment = load_assignment()
    raw = (FIXTURE_DIR / "route_envelope.valid.json").read_bytes()
    assert mapper.accept(assignment.ingress_topic, raw).accepted is True
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=17,
        mode=ControllerMode.LOCAL_PLUS_REMOTE,
    )

    assert mapper.revoke(UID, 1) is True
    assert mapper.active_assignment is None
    assert len(publisher.status_messages) == 1
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=17,
        mode=ControllerMode.LOCAL_PLUS_REMOTE,
    )

    clock.advance(5.0)
    controller.on_local(  # the 1 Hz local sensor keeps publishing
        build_observation(
            domain_id="intersection-a",
            resource_id="sensor-a",
            boot_id=LOCAL_BOOT,
            sequence=5,
            observed_at=clock.utc_now(),
            vehicle_count=10,
        )
    )
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=12,
        mode=ControllerMode.LOCAL_ONLY,
    )
    assert controller.remote_reading is None
    assert controller.decide(clock.monotonic()) == Decision(
        next_green_seconds=12,
        mode=ControllerMode.LOCAL_ONLY,
    )
