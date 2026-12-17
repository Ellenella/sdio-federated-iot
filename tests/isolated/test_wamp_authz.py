"""ISOLATED: WAMP allow/deny, caller binding, RPC dispatch, router config.
NOT live Crossbar evidence (crossbar is not installed)."""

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
    agent_controller_sync_uri,
    agent_read_local_uri,
)
from federation.errors import AuthorizationError
from federation.wamp_authz import WampAuthorizer, deny_controller_sync_impersonation, parse_agent_uri
from federation.wamp_service import (
    ERR_NOT_AUTHORIZED,
    ERR_STALE,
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
    (PROC_SYNC_INTENTS, False),
    ("com.example.hack", False),
    ("sdio.coordinator.v1.poll_assignments.extra", False),
    (agent_read_local_uri("intersection-b"), False),
    (agent_controller_sync_uri("intersection-b"), False),
])
def test_agent_call_matrix(uri, ok):
    assert authz.authorize_call(A, uri).allow is ok


def test_wrong_domain_claim_denied():
    d = authz.authorize_call(A, PROC_POLL_ASSIGNMENTS, claimed_domain="intersection-b")
    assert not d.allow and "wrong domain" in d.reason


@pytest.mark.parametrize("uri,ok", [
    (agent_read_local_uri("intersection-a"), True),
    (agent_controller_sync_uri("intersection-a"), True),
    (agent_controller_sync_uri("intersection-b"), False),  # impersonation
    (agent_read_local_uri("intersection-b"), False),
    ("sdio.agent.v1.intersection-a.read_local.x", False),
    ("sdio.agent.v1.intersection-a.other", False),
    (PROC_REGISTER, False),
])
def test_agent_register_matrix(uri, ok):
    assert authz.authorize_register(A, uri).allow is ok


def test_controller_sync_impersonation_denied_for_agents_and_reconciler():
    for caller in (B, A, REC):
        with pytest.raises(AuthorizationError, match="impersonation"):
            deny_controller_sync_impersonation(caller, "intersection-a")
    deny_controller_sync_impersonation(COORD, "intersection-a")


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
    assert not authz.authorize_register(COORD, "sdio.coordinator.v1.anything").allow


def test_unknown_role_denied():
    assert not authz.authorize_call(_sess("x", "anonymous"), PROC_POLL_ASSIGNMENTS).allow


def test_parse_agent_uri_rejects_dotted_or_bad_domains():
    assert parse_agent_uri("sdio.agent.v1.intersection-a.read_local") == ("intersection-a", "read_local")
    assert parse_agent_uri("sdio.agent.v1.a.b.read_local") is None
    assert parse_agent_uri("sdio.agent.v1.UPPER.read_local") is None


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
        rpc.dispatch(PROC_POLL_ASSIGNMENTS, REC, {})
    assert ei.value.uri == ERR_NOT_AUTHORIZED
    with pytest.raises(RpcError):
        rpc.dispatch(PROC_POLL_ASSIGNMENTS, COORD, {})
    rpc.dispatch(PROC_REGISTER, h.a, {"inventory": [{"resource_id": "light-a"}]})
    wire = rpc.dispatch(PROC_POLL_ASSIGNMENTS, h.a, {})
    assert wire["outcome"] == "ok" and wire["contract"] == "provisional-ubuntu-v1"
    with pytest.raises(RpcError) as ei:
        rpc.dispatch("sdio.coordinator.v1.ack_route", h.a,
                     {"flow_uid": "nope", "route_revision": 1, "role": "destination", "kind": "install",
                      "offer_seq": 1})
    assert ei.value.uri == ERR_STALE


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
