"""DestinationEndpoint: ACK-after-SUBACK, recheck after await, renewal,
authoritative removal, local expiry, end-to-end to the controller.

Evidence level U (fake clock, InMemoryBus, one process).
"""

from __future__ import annotations

import asyncio
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest

from sdio_federated_iot.common.bus import InMemoryBus
from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.control import PollResponse
from sdio_federated_iot.common.errors import UnavailableError
from sdio_federated_iot.common.logging import EventLogger
from sdio_federated_iot.common.models import AckResult, Assignment, Operation, RouteEnvelope
from sdio_federated_iot.common.topics import local_observation, peer_ingress
from sdio_federated_iot.domain.destination import DestinationEndpoint
from sdio_federated_iot.domain.input_mapper import DestinationMapper
from sdio_federated_iot.domain.sensor import build_observation
from sdio_federated_iot.domain.traffic_controller import (
    ControllerService,
    TimingLimits,
    TrafficController,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"
START_UTC = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
S1 = UUID("11111111-1111-4111-8111-111111111111")
S2 = UUID("22222222-2222-4222-8222-222222222222")
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"
BOOT_B = UUID("c7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
BOOT_A = UUID("b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")


def assignment(revision: int = 1, lease: int = 9, generation: int = 1) -> Assignment:
    data = json.loads((FIXTURES / "assignment.destination.valid.json").read_text(encoding="utf-8"))
    data.update(revision=revision, lease_seconds=lease, generation=generation)
    data["source_topic"] = local_observation("intersection-b", "sensor-b")
    data["ingress_topic"] = peer_ingress("intersection-a", "intersection-b", UID, revision)
    return Assignment.model_validate_json(json.dumps(data))


class CountingBus(InMemoryBus):
    def __init__(self) -> None:
        super().__init__()
        self.subscribe_calls: list[str] = []
        self.unsubscribe_calls: list[str] = []
        self.fail_next_subscribe = False
        self.gate: asyncio.Event | None = None
        self.entered: asyncio.Event | None = None

    async def subscribe(self, topic, handler, *, qos=1):
        self.subscribe_calls.append(topic)
        if self.fail_next_subscribe:
            self.fail_next_subscribe = False
            raise UnavailableError("suback refused")
        if self.gate is not None:
            self.entered.set()
            await self.gate.wait()
        await super().subscribe(topic, handler, qos=qos)

    async def unsubscribe(self, topic):
        self.unsubscribe_calls.append(topic)
        await super().unsubscribe(topic)


class World:
    def __init__(self) -> None:
        self.clock = FakeClock(monotonic=100.0, utc=START_UTC)
        self.bus = CountingBus()
        self.log = io.StringIO()

        def logger(component):
            return EventLogger(component=component, domain="intersection-a", run_id="t",
                               clock=self.clock, stream=self.log, host="pc-a")

        self.mapper = DestinationMapper(domain_id="intersection-a", target_slot="upstream-traffic",
                                        controller_id="controller-a", clock=self.clock, publisher=self.bus)
        self.endpoint = DestinationEndpoint(mapper=self.mapper, bus=self.bus, clock=self.clock,
                                            logger=logger("input_mapper"))
        self.controller = TrafficController(domain_id="intersection-a", local_resource_id="sensor-a",
                                            remote_slot="upstream-traffic", clock=self.clock,
                                            limits=TimingLimits())
        self.controller_service = ControllerService(
            controller=self.controller, domain_id="intersection-a", local_resource_id="sensor-a",
            remote_slot="upstream-traffic", controller_id="controller-a", light_id="light-a",
            bus=self.bus, logger=logger("traffic_controller"))
        asyncio.run(self.controller_service.start())

    def run(self, coro):
        return asyncio.run(coro)

    def install(self, a=None, session=S1, poll_start=None):
        return self.run(self.endpoint.install(
            a or assignment(), session_id=session,
            poll_started_monotonic=self.clock.monotonic() if poll_start is None else poll_start))

    def envelope(self, count=25, sequence=1, revision=1) -> bytes:
        obs = build_observation(domain_id="intersection-b", resource_id="sensor-b", boot_id=BOOT_B,
                                sequence=sequence, observed_at=self.clock.utc_now(), vehicle_count=count)
        return RouteEnvelope(flow_uid=UID, assignment_revision=revision, target_domain="intersection-a",
                             target_slot="upstream-traffic", observation=obs).model_dump_json().encode()

    def local(self, count=10, sequence=0):
        obs = build_observation(domain_id="intersection-a", resource_id="sensor-a", boot_id=BOOT_A,
                                sequence=sequence, observed_at=self.clock.utc_now(), vehicle_count=count)
        self.bus.publish(local_observation("intersection-a", "sensor-a"), obs.model_dump_json().encode())

    def events(self):
        return [json.loads(line)["event"] for line in self.log.getvalue().splitlines()]


def test_install_acks_after_subscription_and_data_reaches_controller() -> None:
    w = World()
    ack = w.install()
    assert (ack.result, ack.operation, ack.role.value) == (AckResult.OK, Operation.INSTALL, "destination")
    assert w.bus.subscribed(assignment().ingress_topic)

    w.local(10)
    w.bus.publish(assignment().ingress_topic, w.envelope(25))
    decision = w.controller.decide(w.clock.monotonic())
    assert (decision.next_green_seconds, decision.mode.value) == (17, "LOCAL_PLUS_REMOTE")
    (health,) = w.endpoint.route_health()
    assert health.accepted_count == 1
    assert "destination_installed" in w.events() and "input_accepted" in w.events()


def test_traffic_before_install_or_on_other_revision_never_reaches_controller() -> None:
    w = World()
    w.bus.publish(assignment().ingress_topic, w.envelope())  # not subscribed yet
    w.install()
    w.bus.publish(assignment(revision=2).ingress_topic, w.envelope(revision=2))  # not subscribed
    w.local(10)
    assert w.controller.decide(w.clock.monotonic()).mode.value == "LOCAL_ONLY"


def test_failed_subscribe_reports_unavailable_and_renewal_retries() -> None:
    w = World()
    w.bus.fail_next_subscribe = True
    ack = w.install()
    assert ack.result is AckResult.UNAVAILABLE
    assert not w.endpoint.subscribed_topics
    ack = w.install()  # next poll: same revision renews and resubscribes
    assert ack.result is AckResult.OK
    assert w.endpoint.subscribed_topics == {assignment().ingress_topic}


def test_same_revision_renewal_does_not_resubscribe_and_uses_poll_start() -> None:
    w = World()
    w.install()
    w.clock.advance(3.0)
    poll_start = w.clock.monotonic() - 0.5
    ack = w.install(assignment(generation=2), poll_start=poll_start)
    assert ack.result is AckResult.OK
    assert [t for t in w.bus.subscribe_calls if "/ingress/" in t] == [assignment().ingress_topic]
    assert w.mapper.deadline_monotonic == poll_start + 9


def test_revoke_during_pending_subscribe_yields_stale_ack_and_no_subscription() -> None:
    w = World()

    async def scenario():
        w.bus.gate, w.bus.entered = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(w.endpoint.install(
            assignment(), session_id=S1, poll_started_monotonic=w.clock.monotonic()))
        await w.bus.entered.wait()
        w.mapper.revoke(UID, 1)  # e.g. lost lease / admin removal while SUBACK pending
        w.bus.gate.set()
        return await task

    ack = w.run(scenario())
    assert ack.result is AckResult.TIMEOUT
    assert not w.endpoint.subscribed_topics
    assert not w.bus.subscribed(assignment().ingress_topic)


def test_session_change_during_pending_subscribe_yields_stale_session() -> None:
    w = World()

    async def scenario():
        w.bus.gate, w.bus.entered = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(w.endpoint.install(
            assignment(), session_id=S1, poll_started_monotonic=w.clock.monotonic()))
        await w.bus.entered.wait()
        w.mapper.begin_session(S2)
        w.bus.gate.set()
        return await task

    assert w.run(scenario()).result is AckResult.STALE_SESSION
    assert not w.endpoint.subscribed_topics


def test_mapper_rejections_map_to_ack_results() -> None:
    w = World()
    assert w.install().result is AckResult.OK
    assert w.install(session=S2).result is AckResult.STALE_SESSION
    assert w.install(assignment(revision=2)).result is AckResult.SLOT_CONFLICT
    w2 = World()
    assert w2.install(poll_start=w2.clock.monotonic() - 10).result is AckResult.TIMEOUT
    assert w2.install(poll_start=w2.clock.monotonic() + 1).result is AckResult.INVALID


def test_authoritative_poll_removes_missing_route_before_installing_new_revision() -> None:
    w = World()
    w.install()
    response = PollResponse(session_id=S1, assignments=[assignment(revision=2)])
    acks = w.run(w.endpoint.apply_poll(response, poll_started_monotonic=w.clock.monotonic()))
    assert [(a.operation, a.revision, a.result) for a in acks] == [
        (Operation.REMOVE, 1, AckResult.OK),
        (Operation.INSTALL, 2, AckResult.OK),
    ]
    assert w.endpoint.subscribed_topics == {assignment(revision=2).ingress_topic}
    assert w.bus.unsubscribe_calls == [assignment().ingress_topic]
    # Revision 1 is retired: it can never be reinstalled.
    w.run(w.endpoint.remove(UID, 2, session_id=S1))
    assert w.install(assignment(revision=1)).result is AckResult.STALE_REVISION


def test_empty_authoritative_poll_removes_and_controller_returns_local() -> None:
    w = World()
    w.install()
    w.local(10)
    w.bus.publish(assignment().ingress_topic, w.envelope(25))
    acks = w.run(w.endpoint.apply_poll(PollResponse(session_id=S1, assignments=[]),
                                       poll_started_monotonic=w.clock.monotonic()))
    assert [(a.operation, a.result) for a in acks] == [(Operation.REMOVE, AckResult.OK)]
    # Removal ACK means no further acceptance; the Revoked status reached the controller.
    w.bus.publish(assignment().ingress_topic, w.envelope(25, sequence=2))
    assert w.controller.decide(w.clock.monotonic()).mode.value == "LOCAL_ONLY"
    assert w.endpoint.route_health() == ()


def test_source_assignments_in_poll_are_ignored_here() -> None:
    w = World()
    data = json.loads(assignment().model_dump_json())
    data["role"] = "source"
    source = Assignment.model_validate_json(json.dumps(data))
    acks = w.run(w.endpoint.apply_poll(PollResponse(session_id=S1, assignments=[source]),
                                       poll_started_monotonic=w.clock.monotonic()))
    assert acks == [] and not w.endpoint.subscribed_topics


def test_sweeper_expires_lease_and_unsubscribes_without_wamp() -> None:
    w = World()
    w.install(assignment(lease=3))
    w.clock.advance(2.999)
    assert w.run(w.endpoint.sweep_once()) is False
    w.clock.advance(0.001)
    assert w.run(w.endpoint.sweep_once()) is True
    assert not w.endpoint.subscribed_topics
    assert "lease_expired" in w.events()


def test_run_sweeper_stops_on_event() -> None:
    w = World()
    w.install(assignment(lease=1))

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(w.endpoint.run_sweeper(stop))
        await asyncio.sleep(0)
        w.clock.advance(1.0)
        await asyncio.sleep(0.25)
        stop.set()
        await asyncio.wait_for(task, 1)

    w.run(scenario())
    assert not w.endpoint.subscribed_topics


def test_session_change_releases_then_same_revision_reactivates() -> None:
    w = World()
    w.install()
    w.run(w.endpoint.begin_session(S2))
    assert not w.endpoint.subscribed_topics
    assert w.install(session=S2).result is AckResult.OK
    assert w.endpoint.subscribed_topics == {assignment().ingress_topic}


@pytest.mark.parametrize("payload", [b"{}", b"x" * 9000, b"\xff"])
def test_bad_ingress_is_logged_and_dropped(payload) -> None:
    w = World()
    w.install()
    w.bus.publish(assignment().ingress_topic, payload[:8192])
    assert "input_rejected" in w.events()
    assert w.endpoint.route_health()[0].accepted_count == 0
