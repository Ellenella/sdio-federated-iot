"""ISOLATED: IOFlow reconciler (in-memory client, in-process coordinator).
NOT cluster evidence: the IOFlow CRD is not installed on K3s."""

from __future__ import annotations

import pytest

from federation.errors import NotAuthoritativeError
from sdio.ioflow import IOFLOW_FINALIZER, FlowPhase, IOFlowObject, IOFlowSpec
from sdio.reconciler import InMemoryIOFlowClient, InProcessCoordinatorAPI, IOFlowReconciler
from tests.isolated.helpers import B

pytestmark = pytest.mark.isolated


def _flow(uid="flow-uid-1", generation=1, enabled=True, target="remote-input-1", src_domain="intersection-b"):
    return IOFlowObject(uid=uid, name="b-to-a", namespace="sdio", generation=generation,
                        spec=IOFlowSpec(source_domain=src_domain, source_resource="sensor-b",
                                        destination_domain="intersection-a", destination_target=target,
                                        enabled=enabled))


def _rec(h, *objs, **client_kw):
    client = InMemoryIOFlowClient(objects={o.uid: o for o in objs}, **client_kw)
    return IOFlowReconciler(api=InProcessCoordinatorAPI(h.coord), client=client), client


def _ack_all(h):
    for _ in range(2):
        for s in (h.a, h.b):
            r = h.poll(s)
            for asg in r.assignments:
                h.ack(s, asg)
            for rem in r.removals:
                h.ack_removal(s, rem)


def test_finalizer_persisted_then_configured_after_both_acks(h):
    h.register()
    rec, client = _rec(h, _flow())
    res = rec.reconcile_all()[0]
    assert IOFLOW_FINALIZER in client.objects["flow-uid-1"].finalizers
    assert res.phase is FlowPhase.PENDING and res.route_revision == 1
    _ack_all(h)
    res = rec.reconcile_all()[0]
    assert res.phase is FlowPhase.CONFIGURED
    st = client.objects["flow-uid-1"].status
    assert st.configured is True and st.data_fresh is False  # dataFresh is edge evidence only


def test_finalizer_failure_means_not_offered(h):
    h.register()
    rec, _client = _rec(h, _flow(), fail_finalizer=True)
    res = rec.reconcile_all()[0]
    assert res.phase is FlowPhase.PENDING and "finalizer" in res.reason
    assert h.poll(h.a).assignments == ()


def test_failed_list_is_not_authoritative_empty_and_sends_nothing(h):
    h.register()
    rec, client = _rec(h, _flow())
    rec.reconcile_all()
    seq_before = h.coord._sync_seq

    def boom():
        raise RuntimeError("api timeout")
    client.list_ioflows = boom  # type: ignore[assignment]
    with pytest.raises(NotAuthoritativeError):
        rec.reconcile_all()
    assert h.coord._sync_seq == seq_before
    assert h.coord.flow_status_for("flow-uid-1")["known"] is True  # not disabled


def test_deletion_waits_for_cleanup_then_removes_finalizer_and_keeps_board(h):
    h.register()
    h.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    obj = _flow()
    rec, client = _rec(h, obj)
    rec.reconcile_all()
    _ack_all(h)
    rec.reconcile_all()
    obj.deletion_timestamp = "2026-12-17T00:00:00Z"
    res = rec.reconcile_all()[0]
    assert res.phase is FlowPhase.CLEANUP and not res.finalizer_removed  # removal not ACKed yet
    assert IOFLOW_FINALIZER in obj.finalizers
    _ack_all(h)  # agents ACK removals
    res = rec.reconcile_all()[0]
    assert res.finalizer_removed and res.board_delete_attempted is False
    assert client.board_deletes == []
    with h.coord.store.read() as r:
        assert r.board_mapping(B, "sensor-b") is not None


def test_deletion_finishes_after_conservative_expiry_without_acks(h, clocks):
    h.register()
    obj = _flow()
    rec, _client = _rec(h, obj)
    rec.reconcile_all()
    _ack_all(h)
    obj.deletion_timestamp = "2026-12-17T00:00:00Z"
    assert not rec.reconcile_all()[0].finalizer_removed
    clocks.advance(12.0)  # > lease + margin, agents silent
    assert rec.reconcile_all()[0].finalizer_removed


def test_invalid_spec_reported_and_not_synced(h):
    h.register()
    rec, client = _rec(h, _flow(target="Bad/Target"), _flow(uid="u2", src_domain="intersection-a"))
    results = {r.uid: r for r in rec.reconcile_all()}
    assert results["flow-uid-1"].phase is FlowPhase.INVALID
    assert results["u2"].phase is FlowPhase.INVALID
    assert h.coord.flow_status_for("flow-uid-1")["known"] is False


def test_status_patch_never_mutates_spec_and_respects_generation(h):
    h.register()
    obj = _flow()
    spec = obj.spec
    rec, client = _rec(h, obj)
    rec.reconcile_all()
    assert obj.spec is spec
    # Object moved to generation 2 between list and patch: stale patch skipped.
    stale = _flow(generation=1)
    client.objects[obj.uid] = _flow(generation=2)
    n = len(client.status_patches)
    from sdio.ioflow import IOFlowStatus
    client.patch_status(stale, IOFlowStatus(observed_generation=1))
    assert len(client.status_patches) == n


def test_disabled_flow_withdraws_routes(h):
    h.register()
    obj = _flow()
    rec, _client = _rec(h, obj)
    rec.reconcile_all()
    _ack_all(h)
    obj.spec = IOFlowSpec(source_domain="intersection-b", source_resource="sensor-b",
                          destination_domain="intersection-a", destination_target="remote-input-1", enabled=False)
    obj.generation = 2
    rec.reconcile_all()
    assert h.poll(h.a).removals and h.poll(h.a).assignments == ()


def test_denied_reason_surfaces(h):
    h.register(exportable=False)
    rec, _client = _rec(h, _flow())
    res = rec.reconcile_all()[0]
    assert res.phase is FlowPhase.DENIED and "not exportable" in res.reason


def test_reconciler_restart_new_epoch_accepted(h):
    h.register()
    rec1, client = _rec(h, _flow())
    rec1.reconcile_all()
    rec2 = IOFlowReconciler(api=InProcessCoordinatorAPI(h.coord), client=client)
    rec2.reconcile_all()  # new epoch, seq 1 accepted


# ---------------------------------------------------------------- management unreachable (spec §10)

class _FlakyAPI:
    """Wraps the in-process coordinator API; ``down=True`` simulates a control transport failure."""

    def __init__(self, inner):
        self.inner, self.down, self.calls = inner, False, 0

    def sync_intents(self, request):
        self.calls += 1
        if self.down:
            raise RuntimeError("wamp.error.no_such_procedure")
        return self.inner.sync_intents(request)

    def flow_status(self, flow_uid):
        return self.inner.flow_status(flow_uid)


def _cond(status_obj, ctype="ManagementUnreachable"):
    return next((c for c in status_obj.conditions if c["type"] == ctype), None)


def _configured_with_flaky(h, *objs):
    from sdio.reconciler import IOFlowReconciler as R
    h.register()
    client = InMemoryIOFlowClient(objects={o.uid: o for o in (objs or (_flow(),))})
    api = _FlakyAPI(InProcessCoordinatorAPI(h.coord))
    t = {"now": 1000.0}
    rec = R(api=api, client=client, clock=lambda: t["now"], wall=lambda: f"2026-12-20T00:00:{int(t['now']) % 60:02d}Z")
    rec.reconcile_all()
    _ack_all(h)
    assert rec.reconcile_all()[0].phase is FlowPhase.CONFIGURED
    client.objects["flow-uid-1"].status.data_fresh = True   # as if the destination had reported fresh data
    return rec, client, api, t


def test_unreachable_first_pass_adds_condition_and_keeps_last_known_status(h):
    rec, client, api, t = _configured_with_flaky(h)
    api.down = True
    with pytest.raises(NotAuthoritativeError, match="coordinator unreachable"):
        rec.reconcile_all()
    st = client.objects["flow-uid-1"].status
    c = _cond(st)
    assert c["status"] == "True" and c["reason"] == "ControlTransportFailure"
    # Not fabricated: phase, configured, dataFresh, revision are the last known values.
    assert st.phase is FlowPhase.CONFIGURED and st.configured is True and st.data_fresh is True
    assert st.route_revision == 1 and st.reason == "destination and source ACKed current revision"


def test_unreachable_longer_than_longest_lease_degrades(h):
    from sdio.reconciler import UNREACHABLE_DEGRADE_AFTER_S
    assert UNREACHABLE_DEGRADE_AFTER_S == 10.0
    rec, client, api, t = _configured_with_flaky(h)
    api.down = True
    for dt in (0.0, 4.0, 10.0):                  # at exactly 10 s: not yet
        t["now"] = 1000.0 + dt
        with pytest.raises(NotAuthoritativeError):
            rec.reconcile_all()
        assert client.objects["flow-uid-1"].status.phase is FlowPhase.CONFIGURED
    first_transition = _cond(client.objects["flow-uid-1"].status)["lastTransitionTime"]
    t["now"] = 1010.5
    with pytest.raises(NotAuthoritativeError):
        rec.reconcile_all()
    st = client.objects["flow-uid-1"].status
    assert st.phase is FlowPhase.DEGRADED and st.reason == "management unreachable"
    assert st.data_fresh is False and st.route_revision == 1
    assert _cond(st)["lastTransitionTime"] == first_transition    # condition did not flap


def test_recovery_restores_normal_status_and_clears_condition(h):
    rec, client, api, t = _configured_with_flaky(h)
    api.down = True
    for dt in (0.0, 11.0):
        t["now"] = 1000.0 + dt
        with pytest.raises(NotAuthoritativeError):
            rec.reconcile_all()
    assert client.objects["flow-uid-1"].status.phase is FlowPhase.DEGRADED
    api.down = False
    t["now"] = 1013.0
    res = rec.reconcile_all()[0]
    st = client.objects["flow-uid-1"].status
    assert res.phase is FlowPhase.CONFIGURED and st.reason != "management unreachable"
    assert _cond(st)["status"] == "False" and _cond(st)["reason"] == "CoordinatorReachable"
    # The outage clock restarts: a new failure is "first pass" again, not Degraded.
    api.down = True
    t["now"] = 1014.0
    with pytest.raises(NotAuthoritativeError):
        rec.reconcile_all()
    assert client.objects["flow-uid-1"].status.phase is FlowPhase.CONFIGURED


def test_unreachable_does_not_degrade_disabled_denied_or_deleting_flows(h):
    rec, client, api, t = _configured_with_flaky(h)
    obj = client.objects["flow-uid-1"]
    obj.spec = IOFlowSpec(**{**obj.spec.__dict__, "enabled": False})
    rec.reconcile_all()
    assert obj.status.phase is FlowPhase.PENDING and obj.status.reason == "disabled"
    api.down = True
    for dt in (0.0, 11.0):
        t["now"] = 1000.0 + dt
        with pytest.raises(NotAuthoritativeError):
            rec.reconcile_all()
    assert obj.status.phase is FlowPhase.PENDING and obj.status.reason == "disabled"
    assert _cond(obj.status)["status"] == "True"


def test_unreachable_status_patch_failure_is_tolerated(h):
    rec, client, api, t = _configured_with_flaky(h)
    api.down = True

    def boom(*_a, **_k):
        raise RuntimeError("k8s down")
    client.patch_status = boom
    with pytest.raises(NotAuthoritativeError):
        rec.reconcile_all()


def test_status_conditions_roundtrip_through_mapping():
    from sdio.ioflow import IOFlowStatus
    raw = {"metadata": {"uid": "u", "name": "n", "namespace": "sdio", "generation": 2},
           "spec": {"sourceDomain": "intersection-b", "sourceResource": "sensor-b", "destinationDomain":
                    "intersection-a", "destinationTarget": "upstream-traffic"},
           "status": {"phase": "Degraded", "conditions": [{"type": "ManagementUnreachable", "status": "True",
                                                           "reason": "ControlTransportFailure", "message": "m",
                                                           "lastTransitionTime": "2026-12-20T00:00:00Z"}]}}
    obj = IOFlowObject.from_mapping(raw)
    assert obj.status.to_dict()["conditions"] == raw["status"]["conditions"]
    assert IOFlowStatus().to_dict()["conditions"] == []
