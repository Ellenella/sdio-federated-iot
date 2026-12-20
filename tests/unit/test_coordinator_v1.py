"""CoordinatorV1Port: spec-shaped agent <-> Ubuntu provisional-ubuntu-v1 wire."""

import asyncio
import json
import uuid

import pytest

from sdio_federated_iot.common.models import Assignment
from sdio_federated_iot.domain.coordinator_v1 import CoordinatorV1Port
from sdio_federated_iot.domain.wamp_client import FederationError

P = "sdio.coordinator.v1."
UID = "7c6582ec-32a2-470a-9d7b-2e75bc5a5c7e"
ENDPOINTS = {"intersection-a": ("intersection-a.lab", 8883)}


class FakeRpc:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.replies: dict[str, list] = {}
        self.errors: dict[str, str] = {}

    async def call(self, uri: str, request: dict):
        self.calls.append((uri, request))
        if uri in self.errors:
            raise FederationError(self.errors[uri])
        queue = self.replies.get(uri)
        return queue.pop(0) if queue else {"ok": True}

    def acks(self) -> list[dict]:
        return [req for uri, req in self.calls if uri == P + "ack_route"]


def assignment(role: str, domain: str, revision: int = 1, offer_seq: int = 1, **extra) -> dict:
    return {
        "flow_uid": UID, "flow_generation": 1, "route_revision": revision, "role": role, "domain_id": domain,
        "source_domain": "intersection-b", "source_resource": "sensor-b", "destination_domain": "intersection-a",
        "destination_target": "upstream-traffic", "schema": "sdio.observation.v1", "lease_seconds": 10,
        "session_id": "4242", "offer_seq": offer_seq, **extra,
    }


def ok(*assignments, removals=()):
    return {"contract": "provisional-ubuntu-v1", "outcome": "ok", "assignments": list(assignments),
            "removals": list(removals), "detail": ""}


def run(coro):
    return asyncio.run(coro)


async def registered(domain: str = "intersection-a") -> tuple[CoordinatorV1Port, FakeRpc, str]:
    rpc = FakeRpc()
    port = CoordinatorV1Port(rpc, domain, ENDPOINTS)
    reply = await port.register({"agent_instance": str(uuid.uuid4()), "resources": [
        {"id": "sensor-a", "kind": "sensor", "capability": "vehicle-count", "schema": "traffic.observation.v1",
         "export": False},
        {"id": "controller-a-remote-input", "kind": "controller-input", "capability": "vehicle-count",
         "schema": "traffic.observation.v1", "slot": "upstream-traffic", "export": False},
    ]})
    return port, rpc, reply["session_id"]


def test_register_translates_inventory_and_issues_local_session() -> None:
    port, rpc, session = run(registered())
    uri, payload = rpc.calls[0]
    assert uri == P + "register"
    assert payload["inventory"] == [
        {"resource_id": "sensor-a", "kind": "sensor", "exportable": False,
         "metadata": {"capability": "vehicle-count", "schema": "traffic.observation.v1"}},
        {"resource_id": "upstream-traffic", "kind": "actuator-input", "exportable": False,
         "metadata": {"capability": "vehicle-count", "schema": "traffic.observation.v1"}},
    ]
    assert uuid.UUID(session) and port.session_id == session


def test_destination_assignment_becomes_valid_spec_assignment() -> None:
    async def go():
        port, rpc, session = await registered()
        rpc.replies[P + "poll_assignments"] = [ok(assignment("destination", "intersection-a"))]
        reply = await port.poll({"session_id": session})
        assert reply["session_id"] == session
        a = Assignment.model_validate_json(json.dumps(reply["assignments"][0]))
        assert a.uid == UID and a.revision == 1 and a.target_slot == "upstream-traffic"
        assert a.ingress_topic == f"domains/intersection-a/federation/ingress/intersection-b/{UID}/1"
        assert a.source_topic == "domains/intersection-b/resources/sensor-b/observations"
        assert (a.peer_endpoint.host, a.peer_endpoint.port) == ENDPOINTS["intersection-a"]
    run(go())


def test_foreign_or_wrong_schema_assignments_are_dropped() -> None:
    async def go():
        port, rpc, session = await registered()
        rpc.replies[P + "poll_assignments"] = [ok(
            assignment("source", "intersection-a"),  # A is not the source
            assignment("destination", "intersection-b"),  # not addressed to A
            assignment("destination", "intersection-a", schema="other.v1"),
        )]
        reply = await port.poll({"session_id": session})
        assert reply["assignments"] == [] and port.invalid_assignments == 3
    run(go())


def test_install_ack_echoes_offer_seq_and_renewal_is_reacked() -> None:
    async def go():
        port, rpc, session = await registered()
        rpc.replies[P + "poll_assignments"] = [
            ok(assignment("destination", "intersection-a", offer_seq=5)),
            ok(assignment("destination", "intersection-a", offer_seq=6)),
        ]
        await port.poll({"session_id": session})
        await port.ack({"session_id": session, "uid": UID, "revision": 1, "role": "destination",
                        "operation": "install", "result": "ok"})
        await port.poll({"session_id": session})  # renewal: same revision, new offer
        assert rpc.acks() == [
            {"flow_uid": UID, "route_revision": 1, "role": "destination", "kind": "install", "offer_seq": 5},
            {"flow_uid": UID, "route_revision": 1, "role": "destination", "kind": "install", "offer_seq": 6},
        ]
    run(go())


def test_removal_acked_by_agent_or_on_next_poll() -> None:
    async def go():
        port, rpc, session = await registered()
        removal = {"flow_uid": UID, "route_revision": 1, "role": "destination", "domain_id": "intersection-a",
                   "destination_target": "upstream-traffic", "source_resource": "sensor-b"}
        rpc.replies[P + "poll_assignments"] = [ok(removals=[removal]), ok(), ok()]
        await port.poll({"session_id": session})
        assert rpc.acks() == []  # the agent has not applied the reply yet
        await port.poll({"session_id": session})  # agent held no route: ACK before polling
        assert rpc.acks() == [{"flow_uid": UID, "route_revision": 1, "role": "destination", "kind": "removal"}]
        await port.poll({"session_id": session})
        assert len(rpc.acks()) == 1  # exactly once
    run(go())


def test_agent_removal_ack_is_translated_once() -> None:
    async def go():
        port, rpc, session = await registered()
        removal = {"flow_uid": UID, "route_revision": 1, "role": "destination", "domain_id": "intersection-a"}
        rpc.replies[P + "poll_assignments"] = [ok(removals=[removal])]
        await port.poll({"session_id": session})
        req = {"session_id": session, "uid": UID, "revision": 1, "role": "destination", "operation": "remove",
               "result": "ok"}
        await port.ack(req)
        await port.ack(req)  # unrequested repeat: no second coordinator ACK
        assert rpc.acks() == [{"flow_uid": UID, "route_revision": 1, "role": "destination", "kind": "removal"}]
    run(go())


@pytest.mark.parametrize("outcome,code", [("not_registered", "sdio.error.stale_session"),
                                          ("error", "sdio.error.unavailable"),
                                          ("timeout", "sdio.error.unavailable")])
def test_non_ok_outcomes_are_not_authoritative(outcome: str, code: str) -> None:
    async def go():
        port, rpc, session = await registered()
        rpc.replies[P + "poll_assignments"] = [{"outcome": outcome, "assignments": [], "removals": []}]
        with pytest.raises(FederationError) as caught:
            await port.poll({"session_id": session})
        assert caught.value.code == code
    run(go())


def test_stale_local_session_and_unknown_offer_rejected() -> None:
    async def go():
        port, rpc, session = await registered()
        with pytest.raises(FederationError) as caught:
            await port.poll({"session_id": str(uuid.uuid4())})
        assert caught.value.code == "sdio.error.stale_session"
        with pytest.raises(FederationError) as caught:
            await port.ack({"session_id": session, "uid": UID, "revision": 9, "role": "destination",
                            "operation": "install", "result": "ok"})
        assert caught.value.code == "sdio.error.stale_revision"
    run(go())


def test_router_error_uris_are_mapped() -> None:
    async def go():
        port, rpc, session = await registered()
        rpc.errors[P + "poll_assignments"] = "sdio.error.stale"
        with pytest.raises(FederationError) as caught:
            await port.poll({"session_id": session})
        assert caught.value.code == "sdio.error.stale_revision"
    run(go())


def test_read_local_wrapper_and_snapshot_correlation() -> None:
    corr = str(uuid.uuid4())
    obs = {"schema": "traffic.observation.v1", "resource_id": "sensor-b", "domain_id": "intersection-b"}

    async def handler(request: dict) -> dict:
        assert request == {"resource_id": "sensor-b", "request_id": corr}
        return {"request_id": corr, "observation": obs}

    wrapped = CoordinatorV1Port.wrap_read_local(handler)
    assert run(wrapped({"resource_id": "sensor-b", "correlation_id": corr})) == {**obs, "correlation_id": corr}

    async def go():
        port, rpc, session = await registered()
        rpc.replies[P + "request_snapshot"] = [{**obs, "correlation_id": corr}]
        reply = await port.snapshot({"session_id": session, "source_domain": "intersection-b",
                                     "resource_id": "sensor-b", "request_id": corr})
        assert reply == {"request_id": corr, "observation": obs}
        rpc.replies[P + "request_snapshot"] = [{**obs, "correlation_id": "other"}]
        with pytest.raises(FederationError):
            await port.snapshot({"session_id": session, "source_domain": "intersection-b",
                                 "resource_id": "sensor-b", "request_id": corr})
    run(go())


def test_discover_filters_to_requested_source_sensors() -> None:
    async def go():
        port, rpc, session = await registered()
        rpc.replies[P + "discover"] = [{"resources": [
            {"domain_id": "intersection-b", "resource_id": "sensor-b", "kind": "sensor"},
            {"domain_id": "intersection-c", "resource_id": "sensor-c", "kind": "sensor"},
        ]}]
        reply = await port.discover({"session_id": session, "source_domain": "intersection-b",
                                     "capability": "vehicle-count", "schema": "traffic.observation.v1"})
        assert [r["resource_id"] for r in reply["resources"]] == ["sensor-b"]
    run(go())
