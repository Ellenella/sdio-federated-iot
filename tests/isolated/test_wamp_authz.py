"""ISOLATED: WAMP allow/deny (sdio-spec-v1 URIs), caller binding, RPC dispatch, router config.
NOT live Crossbar evidence and NOT R01-R10 evidence."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from federation.contracts import (
    PROC_FLOW_STATUS,
    PROC_POLL_ASSIGNMENTS,
    PROC_REGISTER,
    PROC_SYNC_INTENTS,
    ROLE_AGENT,
    ROLE_COORDINATOR,
    ROLE_RECONCILER,
    SessionInfo,
    agent_read_local_uri,
    domain_proc_uri,
)
from federation.wamp_authz import WampAuthorizer, parse_agent_uri
from federation.wamp_service import (
    ERR_NOT_AUTHORIZED,
    ERR_STALE_SESSION,
    CallerBinder,
    CoordinatorRpc,
    RpcError,
    default_principals,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_crossbar_config import validate  # noqa: E402

pytestmark = pytest.mark.isolated
authz = WampAuthorizer()


def _sess(domain: str, role: str) -> SessionInfo:
    return SessionInfo(domain_id=domain, session_id="s1", authid=domain, authrole=role)


A = _sess("intersection-a", ROLE_AGENT)
B = _sess("intersection-b", ROLE_AGENT)
COORD = _sess("sdio-coordinator", ROLE_COORDINATOR)
REC = _sess("sdio-reconciler", ROLE_RECONCILER)


@pytest.mark.parametrize("uri,ok", [
    (PROC_POLL_ASSIGNMENTS, True),
    (domain_proc_uri("intersection-a", "poll"), True),
    (domain_proc_uri("intersection-b", "poll"), False),   # another domain's URI
    ("sdio.domain.a.poll.extra", False),
    ("sdio.domain.c.poll", False),
    (PROC_SYNC_INTENTS, False),
    ("com.example.hack", False),
    ("sdio.coordinator.v1.poll_assignments", False),       # superseded provisional name
    (agent_read_local_uri("intersection-b"), False),
    ("sdio.agent.b.controller_sync", False),               # dropped (A6)
])
def test_agent_call_matrix(uri, ok):
    assert authz.authorize_call(A, uri).allow is ok


def test_wrong_domain_claim_denied():
    d = authz.authorize_call(A, PROC_POLL_ASSIGNMENTS, claimed_domain="intersection-b")
    assert not d.allow and "wrong domain" in d.reason


@pytest.mark.parametrize("uri,ok", [
    (agent_read_local_uri("intersection-a"), True),
    (agent_read_local_uri("intersection-b"), False),   # impersonation
    ("sdio.agent.a.controller_sync", False),           # dropped (A6)
    ("sdio.agent.a.read_local.x", False),
    ("sdio.agent.v1.intersection-a.read_local", False),
    (domain_proc_uri("intersection-a", "register"), False),
    (PROC_REGISTER, False),
])
def test_agent_register_matrix(uri, ok):
    assert authz.authorize_register(A, uri).allow is ok


def test_reconciler_only_sync_and_status():
    assert authz.authorize_call(REC, PROC_SYNC_INTENTS).allow
    assert authz.authorize_call(REC, PROC_FLOW_STATUS).allow
    assert not authz.authorize_call(REC, PROC_POLL_ASSIGNMENTS).allow
    assert not authz.authorize_call(REC, agent_read_local_uri("intersection-b")).allow
    assert not authz.authorize_register(REC, PROC_SYNC_INTENTS).allow


def test_coordinator_matrix():
    assert authz.authorize_call(COORD, agent_read_local_uri("intersection-b")).allow
    assert not authz.authorize_call(COORD, "com.example.x").allow
    assert authz.authorize_register(COORD, PROC_SYNC_INTENTS).allow
    assert authz.authorize_register(COORD, domain_proc_uri("intersection-b", "snapshot")).allow
    assert not authz.authorize_register(COORD, "sdio.coordinator.v1.anything").allow
    assert not authz.authorize_register(COORD, "sdio.coordinator.v1.register").allow


def test_unknown_role_denied():
    assert not authz.authorize_call(_sess("x", "anonymous"), PROC_POLL_ASSIGNMENTS).allow


def test_parse_agent_uri_rejects_dotted_or_bad_domains():
    assert parse_agent_uri("sdio.agent.a.read_local") == ("intersection-a", "read_local")
    assert parse_agent_uri("sdio.agent.b.read_local") == ("intersection-b", "read_local")
    assert parse_agent_uri("sdio.agent.a.b.read_local") is None
    assert parse_agent_uri("sdio.agent.A.read_local") is None
    assert parse_agent_uri("sdio.agent.intersection-a.read_local") is None


# --- caller binding (identity only from router-disclosed details) ---------
binder = CallerBinder(default_principals())


def test_binder_happy_path_derives_domain_from_authid():
    s = binder.bind("intersection-b", "agent-intersection-b", 12345)
    assert (s.domain_id, s.session_id, s.authrole) == ("intersection-b", "12345", ROLE_AGENT)


@pytest.mark.parametrize("authid,role,session", [
    (None, "agent-intersection-a", 1),              # no disclosure
    ("intersection-a", None, 1),
    ("intersection-a", "agent-intersection-a", None),
    ("mallory", "agent-intersection-a", 1),          # unknown principal
    ("intersection-b", "agent-intersection-a", 1),   # role of another domain
    ("intersection-a", "coordinator", 1),            # role escalation
    ("sdio-reconciler", "coordinator", 1),
])
def test_binder_denials(authid, role, session):
    with pytest.raises(RpcError) as ei:
        binder.bind(authid, role, session)
    assert ei.value.uri == ERR_NOT_AUTHORIZED


def test_rpc_dispatch_denies_cross_role_and_maps_errors(h):
    rpc = CoordinatorRpc(h.coord)
    with pytest.raises(RpcError) as ei:
        rpc.dispatch(PROC_SYNC_INTENTS, h.a, {"epoch": "e", "seq": 1, "full": True, "intents": []})
    assert ei.value.uri == ERR_NOT_AUTHORIZED
    with pytest.raises(RpcError) as ei:
        rpc.dispatch(PROC_POLL_ASSIGNMENTS, REC, {}, uri_domain="intersection-a")
    assert ei.value.uri == ERR_NOT_AUTHORIZED
    with pytest.raises(RpcError):
        rpc.dispatch(PROC_POLL_ASSIGNMENTS, COORD, {}, uri_domain="intersection-a")
    with pytest.raises(RpcError) as ei:   # A on B's URI
        rpc.dispatch(PROC_POLL_ASSIGNMENTS, h.a, {}, uri_domain="intersection-b")
    assert ei.value.uri == ERR_NOT_AUTHORIZED
    reg = rpc.dispatch(PROC_REGISTER, h.a, {"agent_instance": "ba5a89cf-5e1b-4745-a42c-bb6b31db48ca", "resources": [
        {"id": "sensor-a", "kind": "sensor", "capability": "vehicle-count",
         "schema": "traffic.observation.v1", "export": False}]}, uri_domain="intersection-a")
    sid = reg["session_id"]
    wire = rpc.dispatch(PROC_POLL_ASSIGNMENTS, h.a, {"session_id": sid, "sensor_health": [], "route_health": []},
                        uri_domain="intersection-a")
    assert wire == {"session_id": sid, "assignments": []}
    with pytest.raises(RpcError) as ei:
        rpc.dispatch("ack", h.a, {"session_id": sid, "uid": "nope", "revision": 1, "role": "destination",
                                  "operation": "install", "result": "ok", "reason": None},
                     uri_domain="intersection-a")
    assert ei.value.uri == "sdio.error.stale_revision"
    with pytest.raises(RpcError) as ei:   # superseded session id
        rpc.dispatch(PROC_POLL_ASSIGNMENTS, h.a, {"session_id": "1728e5f8-0d3e-40b0-9609-c7f6f7a1e5e5",
                                                  "sensor_health": [], "route_health": []},
                     uri_domain="intersection-a")
    assert ei.value.uri == ERR_STALE_SESSION


# --- router config ---------------------------------------------------------
def test_crossbar_template_passes_static_validation():
    cfg = json.loads((ROOT / "config/crossbar/config.template.json").read_text())
    assert validate(cfg) == []
    assert validate(cfg, rendered=True)  # placeholders must be rendered first


def test_validator_rejects_prefix_and_shared_agent_role():
    cfg = json.loads((ROOT / "config/crossbar/config.template.json").read_text())
    roles = cfg["workers"][0]["realms"][0]["roles"]
    roles[0]["permissions"][0]["match"] = "prefix"
    cfg["workers"][0]["transports"][0]["endpoint"]["interface"] = "0.0.0.0"
    problems = validate(cfg)
    assert any("must be exact" in p for p in problems)
    assert any("binds all interfaces" in p for p in problems)
