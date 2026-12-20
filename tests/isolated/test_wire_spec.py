"""ISOLATED: sdio-spec-v1 wire layer against the SHARED fixtures, plus a full spec session
through CoordinatorRpc (register -> poll -> ACK -> source grant -> removal, snapshot,
discovery, health -> dataFresh). In-process only: NOT router, LAN or R01-R10 evidence.

Fixtures: tests/fixtures/contracts/*.json, copied unchanged from origin/main 2b92185
(Windows A's common/ models). Request-side fixtures must parse (valid) or be rejected
(invalid); response-side fixtures must equal what the coordinator builds.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from federation import wire
from federation.contracts import PROC_ACK_ROUTE, PROC_DISCOVER, PROC_POLL_ASSIGNMENTS, PROC_REGISTER, RouteAssignment, RouteRole
from federation.snapshots import SnapshotService
from federation.wamp_service import CoordinatorRpc, RpcError, run_snapshot
from tests.isolated.helpers import A, B, intent

pytestmark = pytest.mark.isolated
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"


def fx(name: str):
    return json.loads((FIX / name).read_text())


PARSERS = {
    "registration_request": wire.parse_registration,
    "poll_request": wire.parse_poll,
    "ack": wire.parse_ack,
    "discovery_request": wire.parse_discovery,
    "snapshot_request": wire.parse_snapshot,
}


def _request_fixtures(valid: bool):
    out = []
    for f in sorted(FIX.glob("*.json")):
        prefix = f.name.split(".")[0]
        if prefix in PARSERS and f.name.endswith(".invalid.json") is not valid:
            out.append(f.name)
    return out


@pytest.mark.parametrize("name", _request_fixtures(valid=True))
def test_valid_request_fixtures_parse(name):
    PARSERS[name.split(".")[0]](fx(name))


@pytest.mark.parametrize("name", _request_fixtures(valid=False))
def test_invalid_request_fixtures_rejected(name):
    with pytest.raises(wire.WireError) as ei:
        PARSERS[name.split(".")[0]](fx(name))
    assert ei.value.code == wire.ERR_INVALID


def test_fixture_coverage_is_complete():
    """Every shared fixture is either exercised here or explicitly out of Ubuntu scope."""
    handled = set(_request_fixtures(True)) | set(_request_fixtures(False)) | {
        "assignment.destination.valid.json", "poll_response.valid.json", "poll_response.empty.valid.json",
        "registration_response.valid.json", "read_local_request.valid.json", "observation.valid.json",
        "snapshot_response.observation.valid.json", "snapshot_response.error.valid.json",
        "snapshot_response.both.invalid.json", "snapshot_response.neither.invalid.json",
        "snapshot_response.unknown_error_code.invalid.json", "discovery_response.valid.json",
        # Coordinator-built responses can never take these invalid shapes (builders are
        # tested for exact equality with the valid fixtures instead):
        "poll_response.credential_field.invalid.json", "poll_response.missing_assignments.invalid.json",
        "poll_response.non_canonical_ingress.invalid.json", "poll_response.zero_lease.invalid.json",
        "registration_response.zero_interval.invalid.json", "read_local_request.stream_flag.invalid.json",
        # A/B-local (MQTT data plane / local requester): not Ubuntu wire.
        "route_envelope.valid.json", "local_snapshot_request.valid.json",
        "local_snapshot_request.bad_request_id.invalid.json",
    }
    assert {f.name for f in FIX.glob("*.json")} == handled


def test_registration_translates_to_internal_inventory():
    instance, inv = wire.parse_registration(fx("registration_request.valid.json"))
    assert instance == "ba5a89cf-5e1b-4745-a42c-bb6b31db48ca"
    assert inv == [
        {"resource_id": "sensor-b", "kind": "sensor", "exportable": True,
         "metadata": {"capability": "vehicle-count", "schema": "traffic.observation.v1"}},
        {"resource_id": "controller-b-remote-input", "kind": "controller-input", "exportable": False,
         "metadata": {"capability": "vehicle-count", "schema": "traffic.observation.v1", "slot": "upstream-traffic"}},
    ]


@pytest.mark.parametrize("payload", [
    {"inventory": [{"resource_id": "sensor-b", "kind": "sensor", "exportable": True}]},   # provisional shape
    {"agent_instance": "ba5a89cf-5e1b-4745-a42c-bb6b31db48ca", "resources": []},           # empty
    {"agent_instance": "not-a-uuid", "resources": fx("registration_request.valid.json")["resources"]},
    {**fx("registration_request.valid.json"), "extra": 1},
])
def test_registration_never_silently_empty(payload):
    """Amendment A7 / B report item (a): unknown or missing keys fail validation."""
    with pytest.raises(wire.WireError):
        wire.parse_registration(payload)


def _assignment(role: RouteRole = RouteRole.DESTINATION, lease: int = 9) -> RouteAssignment:
    return RouteAssignment(flow_uid=UID, flow_generation=1, route_revision=1, role=role, domain_id=A,
                           source_domain=B, source_resource="sensor-b", destination_domain=A,
                           destination_target="upstream-traffic", schema="traffic.observation.v1",
                           lease_seconds=lease, session_id="s", offer_seq=7, admitted_managed_uid="secret-ish")


def test_built_assignment_equals_shared_fixture():
    built = wire.assignment_to_wire(_assignment(), peer_endpoint=("intersection-a.lab", 8883), max_age_seconds=5)
    assert built == fx("assignment.destination.valid.json")
    sid = fx("poll_response.valid.json")["session_id"]
    assert wire.poll_response(sid, [built]) == fx("poll_response.valid.json")
    assert wire.poll_response(sid, []) == fx("poll_response.empty.valid.json")


def test_built_registration_and_read_local_equal_fixtures():
    assert wire.registration_response("1728e5f8-0d3e-40b0-9609-c7f6f7a1e5e5") == fx("registration_response.valid.json")
    r = fx("read_local_request.valid.json")
    assert wire.read_local_request(r["resource_id"], r["request_id"]) == r


def test_discovery_response_equals_fixture():
    assert {"resources": [wire.discovered_resource(B, "sensor-b", True)]} == fx("discovery_response.valid.json")


@pytest.mark.parametrize("lease", [0, 11])
def test_assignment_lease_outside_1_to_10_never_built(lease):
    with pytest.raises(wire.WireError):
        wire.assignment_to_wire(_assignment(lease=lease), peer_endpoint=("intersection-a.lab", 8883), max_age_seconds=5)


OBS_AT = datetime(2026, 12, 15, 15, 0, 0, tzinfo=timezone.utc)


def test_read_local_reply_fixtures():
    rid = "6f1c2a9e-4b7d-4e0a-9c3f-2d8e5b1a7c40"
    ok = fx("snapshot_response.observation.valid.json")
    obs = wire.parse_read_local_reply(ok, request_id=rid, domain_id=B, resource_id="sensor-b",
                                      now_utc=OBS_AT + timedelta(seconds=1))
    assert obs == fx("observation.valid.json")
    with pytest.raises(wire.WireError) as ei:
        wire.parse_read_local_reply(fx("snapshot_response.error.valid.json"), request_id=rid, domain_id=B,
                                    resource_id="sensor-b")
    assert ei.value.code == wire.ERR_DENIED
    for bad in ("snapshot_response.both.invalid.json", "snapshot_response.neither.invalid.json",
                "snapshot_response.unknown_error_code.invalid.json"):
        with pytest.raises(wire.WireError) as ei:
            wire.parse_read_local_reply(fx(bad), request_id=rid, domain_id=B, resource_id="sensor-b",
                                        now_utc=OBS_AT + timedelta(seconds=1))
        assert ei.value.code == wire.ERR_INVALID, bad


def test_observation_stale_or_wrong_source_rejected():
    o = fx("observation.valid.json")
    with pytest.raises(wire.WireError) as ei:
        wire.parse_observation(o, domain_id=B, resource_id="sensor-b", now_utc=OBS_AT + timedelta(seconds=6))
    assert ei.value.code == wire.ERR_UNAVAILABLE
    with pytest.raises(wire.WireError):
        wire.parse_observation(o, domain_id=A, resource_id="sensor-b", now_utc=OBS_AT)
    with pytest.raises(wire.WireError):
        wire.parse_observation({**o, "traffic_density": "LOW"}, domain_id=B, resource_id="sensor-b", now_utc=OBS_AT)


# ------------------------------------------------- full spec session (in-process)
A_REG = {"agent_instance": "1b1f7a7e-0c1e-4c38-9a53-3f2b3e7b6a01", "resources": [
    {"id": "sensor-a", "kind": "sensor", "capability": "vehicle-count", "schema": "traffic.observation.v1",
     "export": False},
    {"id": "controller-a-remote-input", "kind": "controller-input", "capability": "vehicle-count",
     "schema": "traffic.observation.v1", "slot": "upstream-traffic", "export": False}]}
B_REG = fx("registration_request.valid.json")


@pytest.fixture
def spec(h):
    rpc = CoordinatorRpc(h.coord)

    def call(op, who, payload):
        return rpc.dispatch(op, who, payload, uri_domain=who.domain_id)
    sa = call(PROC_REGISTER, h.a, A_REG)["session_id"]
    sb = call(PROC_REGISTER, h.b, B_REG)["session_id"]
    h.sync(intent(uid=UID, target="upstream-traffic"))
    return h, rpc, call, sa, sb


def _poll(call, who, sid, route_health=()):
    return call(PROC_POLL_ASSIGNMENTS, who, {"session_id": sid, "sensor_health": [], "route_health": list(route_health)})


def _ack(call, who, sid, a, operation="install", result="ok"):
    return call(PROC_ACK_ROUTE, who, {"session_id": sid, "uid": a["uid"], "revision": a["revision"],
                                      "role": a["role"], "operation": operation, "result": result, "reason": None})


def test_spec_session_destination_first_then_source(spec):
    h, _rpc, call, sa, sb = spec
    assert _poll(call, h.b, sb)["assignments"] == []          # no source before destination ACK
    pa = _poll(call, h.a, sa)
    assert pa["session_id"] == sa and len(pa["assignments"]) == 1
    dest = pa["assignments"][0]
    assert dest["role"] == "destination" and dest["target_slot"] == "upstream-traffic"
    assert dest["ingress_topic"] == f"domains/intersection-a/federation/ingress/intersection-b/{UID}/{dest['revision']}"
    assert dest["peer_endpoint"] == {"host": "intersection-a.lab", "port": 8883}
    assert set(dest) == set(fx("assignment.destination.valid.json"))    # no offer_seq, no board tuple
    assert _ack(call, h.a, sa, dest) == {}
    src = _poll(call, h.b, sb)["assignments"][0]
    assert src["role"] == "source" and src["revision"] == dest["revision"] and 1 <= src["lease_seconds"] <= 10
    _ack(call, h.b, sb, src)
    st = h.coord.flow_status_for(UID)
    assert st["configured"] is True and st["data_fresh"] is False
    # destination reports accepted samples -> dataFresh (edge evidence)
    _poll(call, h.a, sa, [{"uid": UID, "revision": dest["revision"], "role": "destination",
                           "accepted_count": 3, "last_valid_sample_age_ms": 400}])
    assert h.coord.flow_status_for(UID)["data_fresh"] is True
    # renewal: same revision, no further ACK required
    h.clocks.advance(2.0)
    h.sync(intent(uid=UID, target="upstream-traffic"))
    assert _poll(call, h.a, sa)["assignments"][0]["revision"] == dest["revision"]


def test_spec_removal_is_absence_then_remove_ack(spec):
    h, _rpc, call, sa, sb = spec
    dest = _poll(call, h.a, sa)["assignments"][0]
    _ack(call, h.a, sa, dest)
    src = _poll(call, h.b, sb)["assignments"][0]
    _ack(call, h.b, sb, src)
    h.sync(intent(uid=UID, target="upstream-traffic", enabled=False))
    assert _poll(call, h.b, sb)["assignments"] == [] and _poll(call, h.a, sa)["assignments"] == []
    _ack(call, h.b, sb, src, operation="remove")
    _ack(call, h.a, sa, dest, operation="remove")
    _ack(call, h.a, sa, dest, operation="remove")   # idempotent retry
    assert h.coord.flow_status_for(UID)["cleanup_complete"] is True


def test_spec_install_failure_withdraws_revision(spec):
    h, _rpc, call, sa, _sb = spec
    dest = _poll(call, h.a, sa)["assignments"][0]
    _ack(call, h.a, sa, dest, result="slot_conflict")
    assert _poll(call, h.a, sa)["assignments"] == []
    assert h.coord.flow_status_for(UID)["destination_active"] is False


def test_spec_stale_session_and_reregistration(spec):
    h, _rpc, call, sa, _sb = spec
    sa2 = call(PROC_REGISTER, h.a, A_REG)["session_id"]
    assert sa2 != sa
    with pytest.raises(RpcError) as ei:
        _poll(call, h.a, sa)
    assert ei.value.uri == wire.ERR_STALE_SESSION
    from federation.contracts import SessionInfo  # another router connection reusing the UUID
    other = SessionInfo(domain_id=A, session_id="router-999", authid=A, authrole=h.a.authrole)
    with pytest.raises(RpcError) as ei:
        _poll(call, other, sa2)
    assert ei.value.uri == wire.ERR_STALE_SESSION
    assert _poll(call, h.a, sa2)["session_id"] == sa2


def test_spec_destination_input_must_be_registered(h):
    rpc = CoordinatorRpc(h.coord)
    call = lambda op, who, p: rpc.dispatch(op, who, p, uri_domain=who.domain_id)  # noqa: E731
    reg = {**A_REG, "resources": A_REG["resources"][:1]}       # A without the controller-input
    sa = call(PROC_REGISTER, h.a, reg)["session_id"]
    call(PROC_REGISTER, h.b, B_REG)
    h.sync(intent(uid=UID, target="upstream-traffic"))
    assert _poll(call, h.a, sa)["assignments"] == []
    assert "destination input not registered" in h.coord.flow_status_for(UID)["reason"]


def test_spec_discovery_only_compatible_exported(spec):
    h, _rpc, call, sa, sb = spec
    d = {"session_id": sa, "source_domain": B, "capability": "vehicle-count", "schema": "traffic.observation.v1"}
    _poll(call, h.b, sb)
    assert call(PROC_DISCOVER, h.a, d) == fx("discovery_response.valid.json")
    # B reports its sensor stale -> still listed, not available
    call(PROC_POLL_ASSIGNMENTS, h.b, {"session_id": sb, "sensor_health": [
        {"resource_id": "sensor-b", "fresh": False, "last_sample_age_ms": 9000, "export": True}], "route_health": []})
    assert call(PROC_DISCOVER, h.a, d)["resources"][0]["available"] is False
    # A's own domain / B asking about A's non-exported sensor -> nothing disclosed
    assert call(PROC_DISCOVER, h.a, {**d, "source_domain": A})["resources"] == []
    assert call(PROC_DISCOVER, h.b, {**d, "session_id": sb, "source_domain": A})["resources"] == []


def test_spec_snapshot_ok_denied_timeout(spec):
    h, rpc, call, sa, sb = spec
    rpc.snapshots = SnapshotService(store=h.coord.store, policy=h.coord.policy, boards=h.coord.boards,
                                    reader=None, clock=h.clocks)  # type: ignore[arg-type]
    _poll(call, h.b, sb)
    rid = "6f1c2a9e-4b7d-4e0a-9c3f-2d8e5b1a7c40"
    req = {"session_id": sa, "source_domain": B, "resource_id": "sensor-b", "request_id": rid}
    calls = []

    async def writer(fn):
        return fn()

    def reader_returning(reply):
        async def read(uri, arg):
            calls.append((uri, arg))
            return reply
        return read

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    obs = {**fx("observation.valid.json"), "observed_at": now}
    out = asyncio.run(run_snapshot(rpc, h.a, req, writer, reader_returning({"request_id": rid, "observation": obs})))
    assert out == {"request_id": rid, "observation": obs}
    assert calls == [("sdio.agent.b.read_local", {"resource_id": "sensor-b", "request_id": rid})]

    async def slow(uri, arg):
        await asyncio.sleep(10)
    rpc_timeout = asyncio.run(asyncio.wait_for(run_snapshot(rpc, h.a, req, writer, slow), timeout=5))
    assert rpc_timeout["error"]["code"] == wire.ERR_TIMEOUT

    denied = asyncio.run(run_snapshot(rpc, h.b, {**req, "session_id": sb, "source_domain": A,
                                                "resource_id": "sensor-a"}, writer, reader_returning({})))
    assert denied == {"request_id": rid, "error": {"code": wire.ERR_DENIED, "message": None}}

    stale_obs = asyncio.run(run_snapshot(rpc, h.a, req, writer, reader_returning(
        {"request_id": rid, "observation": fx("observation.valid.json")})))
    assert stale_obs["error"]["code"] == wire.ERR_UNAVAILABLE
    with pytest.raises(RpcError) as ei:     # correlation_id instead of request_id: invalid
        asyncio.run(run_snapshot(rpc, h.a, fx("snapshot_request.correlation_id.invalid.json"), writer,
                                 reader_returning({})))
    assert ei.value.uri == wire.ERR_INVALID
