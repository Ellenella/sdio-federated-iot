"""ISOLATED: router reconnect and retry handling of the management services (boot-race fix).
NOT R01-R10 or LAN evidence."""

from __future__ import annotations

import asyncio
import threading

import pytest

from federation.errors import NotAuthoritativeError
from federation.wamp_service import RECONNECT_POLICY, build_transport
from sdio.controller.main import RouterNotConnected, WampCoordinatorAPI
from sdio.ioflow import FlowPhase
from sdio.reconciler import InMemoryIOFlowClient, InProcessCoordinatorAPI, IOFlowReconciler
from tests.isolated.test_reconciler import _ack_all, _cond, _flow

pytestmark = pytest.mark.isolated


# ------------------------------------------------------------------ transport policy

def test_both_transports_retry_forever_with_a_short_cap():
    unix = build_transport("unix:/run/user/1000/sdio/crossbar.sock")
    assert unix["max_retries"] == -1 and unix["max_retry_delay"] <= 5.0
    assert unix["endpoint"] == {"type": "unix", "path": "/run/user/1000/sdio/crossbar.sock"}
    for k, v in RECONNECT_POLICY.items():
        assert unix[k] == v


def test_reconnect_policy_does_not_weaken_transport_security(tmp_path):
    with pytest.raises(ValueError, match="ca_file"):
        build_transport("wss://sdio-mgmt.lab:8443/ws")          # TLS verification is never optional
    with pytest.raises(ValueError):
        build_transport("ws://sdio-mgmt.lab:8443/ws")           # plain TCP still refused
    with pytest.raises(ValueError, match="absolute"):
        build_transport("unix:relative.sock")


def test_reconnect_keys_are_accepted_by_autobahn():
    comp = pytest.importorskip("autobahn.wamp.component")
    t = comp._create_transport(0, build_transport("unix:/tmp/x.sock"))
    assert t.max_retries == -1 and t.max_retry_delay == RECONNECT_POLICY["max_retry_delay"]
    assert t.initial_retry_delay == RECONNECT_POLICY["initial_retry_delay"]


# ------------------------------------------------------------------ reconciler without a router

@pytest.fixture
def loop_thread():
    loop = asyncio.new_event_loop()
    th = threading.Thread(target=loop.run_forever, daemon=True)
    th.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    th.join(timeout=5)
    loop.close()


class _Detached:
    def is_attached(self):
        return False

    async def call(self, *_a, **_k):  # pragma: no cover - must never be reached
        raise AssertionError("called a detached session")


@pytest.mark.parametrize("session", [None, _Detached()])
def test_api_fails_fast_without_an_attached_session(loop_thread, session):
    api = WampCoordinatorAPI(lambda: session, loop_thread, timeout_s=5.0)
    with pytest.raises(RouterNotConnected):
        api.sync_intents({"flows": []})
    with pytest.raises(RouterNotConnected):
        api.flow_status("x")


class _SwitchableAPI:
    """In-process coordinator while 'connected'; RouterNotConnected while the router is down."""

    def __init__(self, inner):
        self.inner, self.connected = inner, True

    def sync_intents(self, request):
        if not self.connected:
            raise RouterNotConnected("router not connected")
        return self.inner.sync_intents(request)

    def flow_status(self, flow_uid):
        if not self.connected:
            raise RouterNotConnected("router not connected")
        return self.inner.flow_status(flow_uid)


def test_router_loss_is_reported_not_frozen_and_recovers(h):
    h.register()
    client = InMemoryIOFlowClient(objects={"flow-uid-1": _flow()})
    api = _SwitchableAPI(InProcessCoordinatorAPI(h.coord))
    t = {"now": 1000.0}
    rec = IOFlowReconciler(api=api, client=client, clock=lambda: t["now"],
                           wall=lambda: f"2026-12-20T00:00:{int(t['now']) % 60:02d}Z")
    rec.reconcile_all()
    _ack_all(h)
    assert rec.reconcile_all()[0].phase is FlowPhase.CONFIGURED
    client.objects["flow-uid-1"].status.data_fresh = True

    api.connected = False                      # router down: same handling as a lost coordinator
    with pytest.raises(NotAuthoritativeError):
        rec.reconcile_all()
    st = client.objects["flow-uid-1"].status
    assert _cond(st)["status"] == "True"
    assert st.phase is FlowPhase.CONFIGURED    # last known, not fabricated
    t["now"] += 11.0                           # longer than the longest lease
    with pytest.raises(NotAuthoritativeError):
        rec.reconcile_all()
    st = client.objects["flow-uid-1"].status
    assert st.phase is FlowPhase.DEGRADED and st.data_fresh is False

    api.connected = True                       # router back: normal status, condition cleared
    res = rec.reconcile_all()[0]
    assert res.phase is not FlowPhase.DEGRADED
    assert _cond(client.objects["flow-uid-1"].status)["status"] == "False"
