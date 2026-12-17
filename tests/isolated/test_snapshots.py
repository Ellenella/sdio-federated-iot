"""ISOLATED: one-shot snapshots are authorized, correlated, bounded and can
never activate a stream. NOT LAN evidence."""

from __future__ import annotations

import pytest

from federation.contracts import RunProfile, SnapshotRequest
from federation.errors import AuthorizationError, SnapshotDeniedError
from federation.snapshots import SnapshotService, StaticLocalReader
from tests.isolated.helpers import A, B, integrated_boards, intent

pytestmark = pytest.mark.isolated


def _svc(h, payload=None, echo=True, boards=None):
    return SnapshotService(store=h.coord.store, policy=h.coord.policy, boards=boards or h.coord.boards,
                           reader=StaticLocalReader(payload or {"count": 25}, echo_correlation=echo),
                           clock=h.clocks)


def _req(h, **kw):
    base = dict(requester_domain=A, requester_session=h.a.session_id, source_domain=B,
                source_resource="sensor-b", correlation_id="corr-1", timeout_seconds=2.0)
    base.update(kw)
    return SnapshotRequest(**base)


def _routes_fingerprint(h):
    with h.coord.store.read() as r:
        return [tuple(x) for x in r.c.execute("SELECT * FROM routes")] + \
               [tuple(x) for x in r.c.execute("SELECT * FROM offers")] + \
               [tuple(x) for x in r.c.execute("SELECT * FROM intent_snapshots")] + \
               [tuple(x) for x in r.c.execute("SELECT * FROM slot_reservations")]


def test_authorized_snapshot_is_correlated_and_activates_nothing(h):
    h.register()
    before = _routes_fingerprint(h)
    res = _svc(h).request_snapshot(h.a, _req(h))
    assert res.correlation_id == "corr-1" and res.observation["count"] == 25
    assert _routes_fingerprint(h) == before
    assert h.poll(h.a).assignments == () and h.poll(h.b).assignments == ()


def test_snapshot_does_not_touch_existing_flow(h):
    h.establish()
    before = h.coord.flow_status_for("flow-1")
    _svc(h).request_snapshot(h.a, _req(h))
    after = h.coord.flow_status_for("flow-1")
    assert before == after


def test_denied_snapshot_leaks_no_metadata(h):
    h.register(exportable=False)
    svc = _svc(h, {"secret": "nope"})
    with pytest.raises(SnapshotDeniedError, match="^snapshot denied$"):
        svc.request_snapshot(h.a, _req(h))
    with pytest.raises(SnapshotDeniedError, match="^snapshot denied$"):
        svc.request_snapshot(h.a, _req(h, source_resource="does-not-exist"))
    assert svc.reader.calls == 0  # denied before any read


def test_timeout_bounds_and_correlation(h):
    h.register()
    svc = _svc(h)
    for t in (0, -1, 5.1, 60):
        with pytest.raises(SnapshotDeniedError, match="timeout"):
            svc.request_snapshot(h.a, _req(h, timeout_seconds=t))
    with pytest.raises(SnapshotDeniedError, match="correlation"):
        svc.request_snapshot(h.a, _req(h, correlation_id=""))
    with pytest.raises(SnapshotDeniedError, match="correlation mismatch"):
        _svc(h, echo=False).request_snapshot(h.a, _req(h))


def test_requester_identity_and_session_bound(h):
    h.register()
    svc = _svc(h)
    with pytest.raises(AuthorizationError):  # claims another domain
        svc.request_snapshot(h.a, _req(h, requester_domain=B))
    with pytest.raises(SnapshotDeniedError):  # stale/foreign session
        svc.request_snapshot(h.a, _req(h, requester_session="other"))


def test_non_live_source_denied(h, clocks):
    h.register()
    clocks.advance(20.0)  # > DOMAIN_LIVENESS_S without B polling
    h.poll(h.a)
    with pytest.raises(SnapshotDeniedError):
        _svc(h).request_snapshot(h.a, _req(h))


def test_integrated_requires_board_eligibility(h, clocks):
    boards, _src = integrated_boards(clocks)
    h.register()
    svc = _svc(h, boards=boards)
    with pytest.raises(SnapshotDeniedError):
        svc.request_snapshot(h.a, _req(h))  # no mapping/evidence
