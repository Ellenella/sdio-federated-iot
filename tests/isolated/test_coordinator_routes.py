"""ISOLATED (fake clocks, in-process): registry, destination-first grants,
fencing, poll semantics, renewal, expiry, slot exclusivity, restart.
NOT R01-R10 or LAN evidence."""

from __future__ import annotations

import pytest

from federation.contracts import PollOutcomeKind, RouteRole
from federation.errors import AuthorizationError, NotAuthoritativeError, StaleFenceError
from tests.isolated.helpers import A, B, RECONCILER, agent_session, intent

pytestmark = pytest.mark.isolated


def test_destination_ack_required_before_source_offer(h):
    h.register()
    h.sync(intent())
    pa = h.poll(h.a)
    assert [x.role for x in pa.assignments] == [RouteRole.DESTINATION]
    assert pa.assignments[0].route_revision == 1
    assert h.poll(h.b).assignments == ()  # no source before destination ACK
    h.ack(h.a, pa.assignments[0])
    pb = h.poll(h.b)
    assert [x.role for x in pb.assignments] == [RouteRole.SOURCE]
    assert pb.assignments[0].route_revision == 1


def test_source_ack_before_destination_ack_denied(h):
    h.register()
    h.sync(intent())
    dest = h.poll(h.a).assignments[0]
    with pytest.raises(StaleFenceError):
        h.coord.ack_route(h.b, {"flow_uid": "flow-1", "route_revision": 1, "role": "source",
                                "kind": "install", "offer_seq": dest.offer_seq})


def test_pending_and_healthy_renewal_keep_revision(h):
    h.register()
    h.sync(intent())
    h.sync(intent())  # pending (unACKed) destination is renewed, not churned
    assert h.poll(h.a).assignments[0].route_revision == 1
    h.coord.reconcile_all()
    dest = h.poll(h.a).assignments[0]
    h.ack(h.a, dest)
    src = h.poll(h.b).assignments[0]
    h.ack(h.b, src)
    h.keepalive(30)
    st = h.coord.flow_status_for("flow-1")
    assert st["route_revision"] == 1 and st["configured"] is True


def test_each_poll_serves_new_offer_seq(h):
    dest, _ = h.establish()
    again = h.poll(h.a).assignments[0]
    assert again.route_revision == dest.route_revision
    assert again.offer_seq > dest.offer_seq


def test_install_ack_requires_matching_offer_seq(h):
    h.register()
    h.sync(intent())
    dest = h.poll(h.a).assignments[0]
    bad = {"flow_uid": "flow-1", "route_revision": 1, "role": "destination", "kind": "install"}
    with pytest.raises(StaleFenceError):
        h.coord.ack_route(h.a, bad)  # missing offer_seq
    with pytest.raises(StaleFenceError):
        h.coord.ack_route(h.a, {**bad, "offer_seq": dest.offer_seq + 999})


def test_wrong_domain_cannot_ack_other_domains_route(h):
    h.register()
    h.sync(intent())
    dest = h.poll(h.a).assignments[0]
    with pytest.raises(StaleFenceError):
        h.coord.ack_route(h.b, {"flow_uid": "flow-1", "route_revision": 1, "role": "destination",
                                "kind": "install", "offer_seq": dest.offer_seq})
    with pytest.raises(AuthorizationError):
        h.coord.ack_route(h.b, {"flow_uid": "flow-1", "route_revision": 1, "role": "destination",
                                "kind": "install", "domain_id": A})


def test_stale_session_ack_rejected_and_old_revision_retired(h):
    h.register()
    h.sync(intent())
    old = h.poll(h.a).assignments[0]
    a2 = agent_session(A, "sess-a2")
    h.coord.register(a2, [{"resource_id": "light-a", "exportable": False}])
    with pytest.raises(StaleFenceError):
        h.ack(h.a, old)  # replaced session
    # Never-served-to-new-session revision 1 was served to old session -> retiring
    # until its upper bound; no overlapping revision 2 meanwhile.
    p = h.poll(a2)
    assert p.assignments == ()
    assert [(r.route_revision, r.role) for r in p.removals] == [(1, RouteRole.DESTINATION)]
    h.ack_removal(a2, p.removals[0])
    h.coord.reconcile_all()
    fresh = h.poll(a2).assignments[0]
    assert fresh.route_revision == 2


def test_session_id_cannot_move_between_domains(h):
    h.register("a")
    with pytest.raises(AuthorizationError):
        h.coord.register(agent_session(B, h.a.session_id), [{"resource_id": "sensor-b", "exportable": True}])


def test_poll_error_and_unregistered_are_not_authoritative_empty(h):
    h.register()
    h.coord.poll_degraded = True
    r = h.poll(h.a)
    assert r.outcome is PollOutcomeKind.ERROR and not r.is_authoritative
    with pytest.raises(NotAuthoritativeError):
        h.coord.require_authoritative_poll(r)
    h.coord.poll_degraded = False
    r2 = h.poll(agent_session(A, "never-registered"))
    assert r2.outcome is PollOutcomeKind.NOT_REGISTERED and not r2.is_authoritative


def test_poll_returns_error_when_store_fail_closed(h):
    h.register()
    h.coord.store._mark_fail_closed("simulated corruption")
    r = h.poll(h.a)
    assert r.outcome is PollOutcomeKind.ERROR and "fail-closed" in r.detail


def test_source_lease_capped_by_destination_lower_deadline(h, clocks):
    h.register()
    h.sync(intent())
    dest = h.poll(h.a).assignments[0]
    assert dest.lease_seconds == 10
    clocks.advance(4.0)
    h.ack(h.a, dest)  # proves A received an offer served at t0 with lease 10
    src = h.poll(h.b).assignments[0]
    # lower deadline = t0 - 1s latency + 10 => 5s remaining after 4s
    assert src.lease_seconds == 5


def test_unrenewed_routes_expire_and_recover_with_fresh_revision(h, clocks):
    h.establish()
    for _ in range(12):  # A and B stop polling; reconciler keeps syncing
        clocks.advance(1.0)
        h.sync(intent())
    st = h.coord.flow_status_for("flow-1")
    assert st["configured"] is False
    # domains are no longer live (no polls) -> denied, nothing effective
    clocks.advance(10.0)
    h.sync(intent())
    h.register()  # agents come back
    h.coord.reconcile_all()
    p = h.poll(h.a)
    # Fresh revision (an unserved intermediate revision may have been
    # offered and withdrawn while liveness was still within its window).
    assert p.assignments[0].route_revision > 1


def test_intent_authority_lapse_stops_renewals(h, clocks):
    dest, _ = h.establish()
    clocks.advance(31.0)  # no sync for > INTENT_AUTHORITY_TTL_S
    assert h.poll(h.a).assignments == ()
    assert h.poll(h.b).assignments == ()


def test_duplicate_or_stale_sync_rejected(h):
    h.register()
    h.coord.sync_intents(RECONCILER, {"epoch": "e9", "seq": 5, "full": True, "intents": [intent()]})
    with pytest.raises(StaleFenceError):
        h.coord.sync_intents(RECONCILER, {"epoch": "e9", "seq": 5, "full": True, "intents": [intent()]})
    with pytest.raises(StaleFenceError):
        h.coord.sync_intents(RECONCILER, {"epoch": "e9", "seq": 4, "full": True, "intents": []})
    with pytest.raises(AuthorizationError):
        h.coord.sync_intents(RECONCILER, {"epoch": "e9", "seq": 6, "full": False, "intents": []})


def test_agent_cannot_sync_intents(h):
    with pytest.raises(AuthorizationError):
        h.coord.sync_intents(h.a, {"epoch": "x", "seq": 1, "full": True, "intents": []})


def test_slot_exclusive_between_flows(h):
    h.register()
    h.sync(intent("flow-1"), intent("flow-2"))
    s1 = h.coord.flow_status_for("flow-1")
    s2 = h.coord.flow_status_for("flow-2")
    assert s1["route_revision"] == 1
    assert s2["route_revision"] is None and s2["decision"] == "denied"


def test_generation_change_retires_then_fresh_revision_without_overlap(h):
    dest, src = h.establish()
    h.sync(intent(generation=2))
    pa = h.poll(h.a)
    pb = h.poll(h.b)
    assert pa.assignments == () and pb.assignments == ()  # no overlap while rev 1 retiring
    h.ack_removal(h.b, pb.removals[0])
    h.ack_removal(h.a, pa.removals[0])
    h.coord.reconcile_all()
    new = h.poll(h.a).assignments[0]
    assert new.route_revision == 2 and new.flow_generation == 2


def test_retarget_to_free_slot_waits_for_previous_revision_removal(h):
    """Found in host-mode: a new target slot is free, but the previous revision
    of the SAME flow is still retiring, so no new revision may be offered yet."""
    h.establish()
    h.sync(intent(generation=2, target="remote-input-2"))
    pa = h.poll(h.a)
    pb = h.poll(h.b)
    assert pa.assignments == () and pb.assignments == ()  # no overlap across slots either
    assert h.coord.flow_status_for("flow-1")["reason"] == "waiting for previous revision removal/expiry"
    h.ack_removal(h.b, pb.removals[0])
    h.ack_removal(h.a, pa.removals[0])
    h.coord.reconcile_all()
    new = h.poll(h.a).assignments[0]
    assert new.route_revision == 2 and new.destination_target == "remote-input-2"


def test_install_ack_for_retired_revision_rejected_removal_accepted(h):
    dest, _ = h.establish()
    h.sync(intent(enabled=False))
    with pytest.raises(StaleFenceError):
        h.ack(h.a, dest)
    rem = h.poll(h.a).removals[0]
    h.ack_removal(h.a, rem)
    h.ack_removal(h.a, rem)  # idempotent retry


def test_not_exportable_source_denied_even_when_live(h):
    h.register(exportable=False)
    h.sync(intent())
    st = h.coord.flow_status_for("flow-1")
    assert st["decision"] == "denied" and "not exportable" in st["reason"]
    assert h.poll(h.a).assignments == ()


def test_flow_delete_retains_board_mapping_and_reports_cleanup(h):
    dest, src = h.establish()
    h.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    h.sync()  # full snapshot without the flow => deleted
    st = h.coord.flow_status_for("flow-1")
    assert st["cleanup_complete"] is False  # still awaiting removal ACKs
    for s in (h.b, h.a):
        for rem in h.poll(s).removals:
            h.ack_removal(s, rem)
    assert h.coord.flow_status_for("flow-1")["cleanup_complete"] is True
    with h.coord.store.read() as r:
        assert r.board_mapping(B, "sensor-b") is not None


def test_restart_discards_sessions_and_grants(h, clocks):
    h.establish()
    h.coord.start()  # simulated coordinator restart
    assert h.poll(h.a).outcome is PollOutcomeKind.NOT_REGISTERED
    h.register()
    p = h.poll(h.a)
    assert p.assignments == () and {r.route_revision for r in p.removals} == {1}
    h.sync(intent())
    assert h.poll(h.a).assignments == ()  # rev 1 still possibly effective
    clocks.advance(12.0)  # past restart upper bound (max lease + margin)
    h.register()
    h.sync(intent())
    assert h.poll(h.a).assignments[0].route_revision == 2
