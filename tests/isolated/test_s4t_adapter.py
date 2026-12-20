"""ISOLATED unit tests for the Stack4Things evidence adapter and operator mappings.

Fake Keystone/IoTronic HTTP and a fake Device reader: NOT R09/R10 evidence. The
live-backend tests are scripts/r10_evidence.py (docs/report/evidence/r10/).
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
from typing import Any, Optional

import pytest

from federation.board_verifier import BoardVerifier, EvidenceObservation, EvidenceStatus
from federation.contracts import (
    PROC_OP_BOARD_STATUS,
    PROC_OP_LIST_BOARD_MAPPINGS,
    PROC_OP_SET_BOARD_MAPPING,
    ROLE_OPERATOR,
    S4T_PROVIDER_SCOPE,
    BoardMapping,
    ResourceKey,
    RunProfile,
    SessionInfo,
)
from federation.coordinator import Coordinator
from federation.errors import AuthorizationError, BoardMappingRejectedError
from federation.wamp_service import CoordinatorRpc, RpcError, default_principals
from integrations.stack4things.adapter import (
    BackgroundEvidenceSource,
    DeviceState,
    IoTronicReader,
    S4TEvidenceSource,
    S4TMappingAuthority,
    Secret,
    SourceUnavailable,
    read_secret_file,
)
from tests.isolated.helpers import B, RECONCILER, Harness, agent_session, intent

pytestmark = pytest.mark.isolated

UUID = "6ea93a59-c19a-4084-bcf4-c2373d54a6c1"
OTHER_UUID = "b11efe60-06c8-4032-b20e-837ad9448202"
DEV_UID = "178a76b8-f0e3-4b05-8dac-166e66655869"
PASSWORD = "reader-pw-must-never-leak"
OPERATOR = SessionInfo(domain_id="sdio-operator", session_id="op-1", authid="sdio-operator", authrole=ROLE_OPERATOR)


# ---------------------------------------------------------------- fakes
class FakeDevices:
    def __init__(self, **devices: Optional[DeviceState]) -> None:
        self.devices = {k.replace("_", "-"): v for k, v in devices.items()}
        self.fail: Optional[Exception] = None
        self.reads = 0

    def get(self, name: str) -> Optional[DeviceState]:
        self.reads += 1
        if self.fail:
            raise self.fail
        return self.devices.get(name)


def device(name: str = "board-1", uid: str = DEV_UID, uuid: str = UUID, ready: bool = True,
           deleting: bool = False) -> DeviceState:
    return DeviceState(name=name, uid=uid, board_uuid=uuid, ready=ready, synced=True, generation=2, deleting=deleting)


class FakeHttp:
    """Keystone + IoTronic. ``board`` None -> 404; ``iot_status`` overrides the code."""

    def __init__(self) -> None:
        self.board: Optional[dict[str, Any]] = {"uuid": UUID, "status": "online", "session": "123", "code": "SECRET"}
        self.ks_status = 201
        self.iot_status: list[int] = []   # consumed one per IoTronic request; then 200
        self.raise_exc: Optional[Exception] = None
        self.ks_calls = 0
        self.iot_calls = 0
        self.tokens_seen: list[str] = []

    def __call__(self, req, timeout):
        if self.raise_exc:
            raise self.raise_exc
        url = req.full_url
        if url.endswith("/auth/tokens"):
            self.ks_calls += 1
            assert json.loads(req.data)["auth"]["identity"]["password"]["user"]["password"] == PASSWORD
            return self.ks_status, {"X-Subject-Token": f"tok-{self.ks_calls}"}, b"{}"
        self.iot_calls += 1
        self.tokens_seen.append(req.get_header("X-auth-token"))
        if self.iot_status:
            code = self.iot_status.pop(0)
            if code != 200:
                return code, {}, b""
        if self.board is None:
            return 404, {}, b""
        return 200, {}, json.dumps(self.board).encode()


def make(devs: Optional[FakeDevices] = None, http: Optional[FakeHttp] = None, allowed=("board-1",)):
    devs = devs or FakeDevices(board_1=device())
    http = http or FakeHttp()
    reader = IoTronicReader("http://ks/v3", "http://iot", "sdio-reader", "sdio-reader", Secret(PASSWORD), opener=http)
    auth = S4TMappingAuthority(devices=devs, allowed_devices=list(allowed))
    return S4TEvidenceSource(authority=auth, boards=reader), devs, http, reader, auth


def mapping(uid: str = DEV_UID, board: str = UUID, scope: str = S4T_PROVIDER_SCOPE) -> BoardMapping:
    return BoardMapping(ResourceKey(B, "sensor-b"), scope, uid, board)


# ------------------------------------------------- operational vs provisioning
def test_online_board_matched_with_separate_states():
    src, *_ = make()
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.MATCHED
    assert (o.provisioning_state, o.operational_state) == ("ready", "online")
    assert o.authenticated_board_id == UUID and o.observed_mono is not None


def test_offline_board_is_offline_although_device_ready():
    src, _, http, *_ = make()
    http.board["status"] = "offline"
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.OFFLINE
    assert (o.provisioning_state, o.operational_state) == ("ready", "offline")


def test_online_without_session_is_not_matched():
    src, _, http, *_ = make()
    http.board["session"] = None
    assert src.observe(mapping()).status is EvidenceStatus.OFFLINE


def test_device_not_ready_is_offline_without_iotronic_call():
    src, _, http, *_ = make(devs=FakeDevices(board_1=device(ready=False)))
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.OFFLINE and o.provisioning_state == "not-ready"
    assert http.iot_calls == 0 and http.ks_calls == 0


# ------------------------------------------- authorization before IoTronic
@pytest.mark.parametrize("m,why", [
    (mapping(uid="11111111-2222-3333-4444-555555555555"), "not an allowlisted Device"),
    (mapping(board=OTHER_UUID), "differs from the provider-recorded board"),
    (mapping(board="../../v1/boards"), "not a UUID"),
    (mapping(scope="other"), "foreign provider scope"),
])
def test_unauthorized_mapping_rejected_before_iotronic(m, why):
    src, _, http, *_ = make()
    o = src.observe(m)
    assert o.status is EvidenceStatus.MISMATCH and why in o.detail
    assert o.operational_state == "not queried"
    assert http.iot_calls == 0 and http.ks_calls == 0


def test_device_outside_allowlist_is_never_used_even_if_uid_matches():
    devs = FakeDevices(board_1=device(), rogue=device(name="rogue", uid="u-rogue", uuid=OTHER_UUID))
    src, _, http, *_ = make(devs=devs, allowed=("board-1",))
    o = src.observe(mapping(uid="u-rogue", board=OTHER_UUID))
    assert o.status is EvidenceStatus.MISMATCH and http.iot_calls == 0


# ----------------------------------------------------------- failure handling
def test_iotronic_404_is_not_found():
    src, _, http, *_ = make()
    http.board = None
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.NOT_FOUND and o.operational_state == "absent"


@pytest.mark.parametrize("exc", [socket.timeout("timed out"), urllib.error.URLError("refused"),
                                 ConnectionRefusedError()])
def test_timeouts_and_connection_failures_are_soft(exc):
    src, _, http, *_ = make()
    http.raise_exc = exc
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.SOFT_FAILURE and o.operational_state == "unknown"


def test_5xx_is_soft():
    src, _, http, *_ = make()
    http.iot_status = [503]
    assert src.observe(mapping()).status is EvidenceStatus.SOFT_FAILURE


def test_keystone_rejects_credentials_soft_and_no_iotronic_call():
    src, _, http, *_ = make()
    http.ks_status = 401
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.SOFT_FAILURE and "auth failed" in o.detail
    assert http.iot_calls == 0


def test_expired_token_reauthenticates_once():
    src, _, http, *_ = make()
    assert src.observe(mapping()).status is EvidenceStatus.MATCHED
    http.iot_status = [401]
    assert src.observe(mapping()).status is EvidenceStatus.MATCHED
    assert http.ks_calls == 2 and http.tokens_seen[-1] == "tok-2"


def test_persistent_401_is_soft_auth_failure():
    src, _, http, *_ = make()
    http.iot_status = [401, 401]
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.SOFT_FAILURE and "auth failed" in o.detail


def test_device_api_unavailable_is_soft_without_iotronic_call():
    src, devs, http, *_ = make()
    devs.fail = SourceUnavailable("kubectl: Device read failed")
    o = src.observe(mapping())
    assert o.status is EvidenceStatus.SOFT_FAILURE and o.provisioning_state == "unknown"
    assert http.iot_calls == 0


def test_returned_board_must_be_the_requested_one():
    src, _, http, *_ = make()
    http.board["uuid"] = OTHER_UUID
    assert src.observe(mapping()).status is EvidenceStatus.MISMATCH


def test_credentials_never_in_repr_or_observation():
    src, _, http, reader, _ = make()
    o = src.observe(mapping())
    blob = repr(reader) + repr(o) + str(o)
    assert PASSWORD not in blob and "tok-1" not in blob and "SECRET" not in blob
    assert repr(Secret("x")) == "Secret(***)"


def test_secret_file_must_be_private(tmp_path):
    f = tmp_path / "pw"
    f.write_text("pw\n")
    os.chmod(f, 0o644)
    with pytest.raises(PermissionError):
        read_secret_file(str(f))
    os.chmod(f, 0o600)
    assert read_secret_file(str(f)).reveal() == "pw"


# ------------------------------------------------------ operator resolution
def test_resolve_takes_identity_from_the_device():
    _, _, _, _, auth = make()
    assert auth.resolve("board-1") == (S4T_PROVIDER_SCOPE, DEV_UID, UUID)
    assert auth.resolve("board-1", UUID) == (S4T_PROVIDER_SCOPE, DEV_UID, UUID)


@pytest.mark.parametrize("devs,name,board,why", [
    (FakeDevices(board_1=device()), "rogue", None, "allowlist"),
    (FakeDevices(), "board-1", None, "not found"),
    (FakeDevices(board_1=device(ready=False)), "board-1", None, "not Ready"),
    (FakeDevices(board_1=device(uuid="")), "board-1", None, "no provider-recorded"),
    (FakeDevices(board_1=device(deleting=True)), "board-1", None, "deleted"),
    (FakeDevices(board_1=device()), "board-1", OTHER_UUID, "does not match"),
])
def test_resolve_rejects(devs, name, board, why):
    _, _, http, _, auth = make(devs=devs)
    with pytest.raises(BoardMappingRejectedError, match=why):
        auth.resolve(name, board)
    assert http.iot_calls == 0


# ------------------------------------------- background observer + verifier
def test_background_source_ages_evidence_from_observation_start(clocks):
    src, *_ = make()
    src.clock = clocks
    bg = BackgroundEvidenceSource(src, clock=clocks)
    v = BoardVerifier(profile=RunProfile.INTEGRATED, evidence_source=bg, clock=clocks)
    key, m = ResourceKey(B, "sensor-b"), mapping()
    v.refresh(key, m)                       # registers the target; no result yet
    assert v.remaining_grant_seconds(key, m) == 0
    assert "no observation yet" in v.last_status(key)
    bg.poll_once()                          # observation starts at t0
    clocks.advance(2.5)
    v.refresh(key, m)
    assert v.remaining_grant_seconds(key, m) == 3   # int(6 - 2.5): aged from t0, not refresh time


def test_stale_background_result_is_soft_failure(clocks):
    src, *_ = make()
    src.clock = clocks
    bg = BackgroundEvidenceSource(src, clock=clocks)
    v = BoardVerifier(profile=RunProfile.INTEGRATED, evidence_source=bg, clock=clocks)
    key, m = ResourceKey(B, "sensor-b"), mapping()
    v.refresh(key, m)
    bg.poll_once()
    clocks.advance(7.0)                     # observer stalled for longer than the 6 s TTL
    v.refresh(key, m)
    assert v.remaining_grant_seconds(key, m) == 0
    assert "older than evidence TTL" in v.last_status(key)


def test_observer_survives_adapter_exceptions(clocks):
    class Boom:
        def observe(self, m):
            raise RuntimeError("bug")
    bg = BackgroundEvidenceSource(Boom(), clock=clocks)
    bg.observe(mapping())
    bg.poll_once()
    o = bg.observe(mapping())
    assert o.status is EvidenceStatus.SOFT_FAILURE and o.observed_mono == clocks.monotonic()


# ------------------------------------------------- coordinator operator API
@pytest.fixture
def op(store, clocks):
    src, devs, http, reader, auth = make()
    src.clock = clocks
    bg = BackgroundEvidenceSource(src, clock=clocks)
    boards = BoardVerifier(profile=RunProfile.INTEGRATED, evidence_source=bg, clock=clocks)
    coord = Coordinator.create(store, profile=RunProfile.INTEGRATED, boards=boards, clock=clocks)
    h = Harness(coord, clocks)
    return h, CoordinatorRpc(coord, None, auth), bg, http


def test_operator_maps_board_and_flow_gets_granted(op):
    h, rpc, bg, http = op
    resolved = rpc.resolve_mapping(OPERATOR, {"device": "board-1"})
    out = rpc.dispatch(PROC_OP_SET_BOARD_MAPPING, OPERATOR, {"domain_id": B, "resource_id": "sensor-b"},
                       resolved=resolved)
    assert out["mapping"]["external_board_id"] == UUID and out["mapping"]["managed_uid"] == DEV_UID
    h.register()
    h.sync(intent())
    h.coord.tick(); bg.poll_once(); h.clocks.advance(2.0); h.coord.tick()
    st = rpc.dispatch(PROC_OP_BOARD_STATUS, OPERATOR, {"domain_id": B, "resource_id": "sensor-b"})
    assert st["provisioning_state"] == "ready" and st["operational_state"] == "online" and st["eligible"]
    assert st["flows"][0]["flow_uid"] == "flow-1"
    assert h.poll(h.a).assignments  # destination offered: board proof admitted the flow


def test_board_status_offline_board_not_eligible(op):
    h, rpc, bg, http = op
    rpc.dispatch(PROC_OP_SET_BOARD_MAPPING, OPERATOR, {"domain_id": B, "resource_id": "sensor-b"},
                 resolved=rpc.resolve_mapping(OPERATOR, {"device": "board-1"}))
    http.board["status"] = "offline"
    h.coord.tick(); bg.poll_once(); h.clocks.advance(2.0); h.coord.tick()
    st = rpc.dispatch(PROC_OP_BOARD_STATUS, OPERATOR, {"domain_id": B, "resource_id": "sensor-b"})
    assert (st["provisioning_state"], st["operational_state"], st["eligible"]) == ("ready", "offline", False)


def test_board_status_for_unmapped_resource_rejected_without_iotronic(op):
    h, rpc, bg, http = op
    with pytest.raises(RpcError) as e:
        rpc.dispatch(PROC_OP_BOARD_STATUS, OPERATOR, {"domain_id": B, "resource_id": "camera-9"})
    assert e.value.uri == "sdio.error.denied" and http.iot_calls == 0


@pytest.mark.parametrize("caller", [RECONCILER, agent_session(B)])
def test_non_operators_cannot_touch_mappings(op, caller):
    h, rpc, *_ = op
    for proc in (PROC_OP_SET_BOARD_MAPPING, PROC_OP_LIST_BOARD_MAPPINGS, PROC_OP_BOARD_STATUS):
        with pytest.raises(RpcError) as e:
            rpc.dispatch(proc, caller, {"domain_id": B, "resource_id": "sensor-b"}, resolved=("s4t", "u", UUID))
        assert e.value.uri == "sdio.error.not_authorized"
    with pytest.raises(RpcError):
        rpc.resolve_mapping(caller, {"device": "board-1"})
    with pytest.raises(AuthorizationError):
        h.coord.operator_set_board_mapping(caller, B, "sensor-b", ("s4t", DEV_UID, UUID))


def test_payload_cannot_inject_board_identity(op):
    h, rpc, *_ = op
    with pytest.raises(RpcError, match="does not match"):
        rpc.resolve_mapping(OPERATOR, {"device": "board-1", "board_id": OTHER_UUID})
    with pytest.raises(RpcError, match="resolved Device identity"):
        rpc.dispatch(PROC_OP_SET_BOARD_MAPPING, OPERATOR,
                     {"domain_id": B, "resource_id": "sensor-b", "managed_uid": "x", "external_board_id": OTHER_UUID})


def test_one_board_cannot_back_two_resources(op):
    h, rpc, *_ = op
    res = rpc.resolve_mapping(OPERATOR, {"device": "board-1"})
    rpc.dispatch(PROC_OP_SET_BOARD_MAPPING, OPERATOR, {"domain_id": B, "resource_id": "sensor-b"}, resolved=res)
    with pytest.raises(RpcError, match="already mapped"):
        rpc.dispatch(PROC_OP_SET_BOARD_MAPPING, OPERATOR, {"domain_id": B, "resource_id": "sensor-c"}, resolved=res)


def test_isolated_profile_has_no_mapping_authority(h):
    rpc = CoordinatorRpc(h.coord, None, None)
    with pytest.raises(RpcError, match="integrated profile"):
        rpc.resolve_mapping(OPERATOR, {"device": "board-1"})


def test_operator_principal_is_bound_to_operator_role():
    p = default_principals()["sdio-operator"]
    assert (p.role, p.router_role) == (ROLE_OPERATOR, "operator")


def test_validator_rejects_operator_on_lan_listener():
    import copy
    import pathlib
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "scripts"))
    import validate_crossbar_config as vc  # type: ignore[import-not-found]
    cfg = json.loads((pathlib.Path(__file__).resolve().parents[2] / "config/crossbar/config.template.json").read_text())
    assert vc.validate(cfg) == []
    bad = copy.deepcopy(cfg)
    for t in bad["workers"][0]["transports"]:
        if t["endpoint"]["type"] == "tcp":
            t["paths"]["ws"]["auth"]["ticket"]["principals"]["sdio-operator"] = {
                "ticket": "${SDIO_TICKET_OPERATOR}", "role": "operator"}
    assert any("non-agent" in p for p in vc.validate(bad))


def test_observation_dataclass_backward_compatible():
    o = EvidenceObservation(EvidenceStatus.MATCHED, "s", "u", "b", "b")
    assert o.observed_mono is None and o.provisioning_state == ""



def _worst_source_lease(store_dir, ttl, observer_iv, obs_phase, b_offset, obs_dur=0.5):
    """Fake-clock replay of the live timing (R10 run 20261220T152037Z): observer every
    ``observer_iv`` at phase ``obs_phase``, each result visible ``obs_dur`` after its start,
    coordinator tick every 1 s (refresh consumes every tick), reconciler sync every 3 s,
    agents A and B poll every 2 s, B offset by ``b_offset``. Returns B's smallest lease."""
    from federation.clocks import FakeClocks
    from federation.sqlite_store import SqliteStore
    clocks = FakeClocks(mono=1000.0)
    s = SqliteStore(path=store_dir / f"c-{ttl}-{obs_phase}-{b_offset}.db", create_if_missing=True)
    s.open()
    src, *_ = make()
    src.clock = clocks
    bg = BackgroundEvidenceSource(src, clock=clocks, interval_s=observer_iv)
    boards = BoardVerifier(profile=RunProfile.INTEGRATED, evidence_source=bg, clock=clocks,
                           refresh_interval_s=0.0, evidence_ttl_s=ttl)
    c = Coordinator.create(s, profile=RunProfile.INTEGRATED, boards=boards, clock=clocks)
    h = Harness(c, clocks)
    rpc = CoordinatorRpc(c, None, src.authority)
    rpc.dispatch(PROC_OP_SET_BOARD_MAPPING, OPERATOR, {"domain_id": B, "resource_id": "sensor-b"},
                 resolved=rpc.resolve_mapping(OPERATOR, {"device": "board-1"}))
    h.register(); h.sync(intent()); c.tick()
    leases, t, next_obs, deliver, got = [], 0.0, obs_phase, None, None
    while t < 60:
        if deliver is not None and t >= deliver:
            with bg._lock:
                bg._results.update(got)
            deliver = None
        if t >= next_obs:  # observation starts now; its result becomes visible obs_dur later
            saved = dict(bg._results); bg.poll_once(); got = dict(bg._results)
            bg._results.clear(); bg._results.update(saved)
            deliver, next_obs = t + obs_dur, next_obs + observer_iv
        if t % 1.0 == 0:
            c.tick()
        if t % 3.0 == 0:
            h.sync(intent())
        for who, ph in ((h.a, 0.0), (h.b, b_offset)):
            if t >= 6 and (t - ph) % 2.0 == 0:
                for a in h.poll(who).assignments:
                    h.ack(who, a)
                    if who is h.b:
                        leases.append(a.lease_seconds)
        clocks.advance(0.25); t += 0.25
    s.close()
    return min(leases) if leases else 0


@pytest.mark.parametrize("obs_phase,b_offset", [(0.25, 1.75), (0.5, 1.5), (0.75, 1.0)])
def test_source_lease_outlasts_poll_with_safe_ttl(tmp_path, obs_phase, b_offset):
    """Regression for the R10 revision churn: with the old 6 s TTL the source lease drops
    to <= one 2 s poll (reproduced here), so it lapses at renewal; 10 s keeps it >= 3 s."""
    assert _worst_source_lease(tmp_path, 6.0, 1.0, obs_phase, b_offset) <= 2   # not longer than one poll
    assert _worst_source_lease(tmp_path, 10.0, 1.0, obs_phase, b_offset) >= 3


def test_min_safe_evidence_ttl_rejects_the_old_default():
    from federation.board_verifier import min_safe_evidence_ttl
    need = min_safe_evidence_ttl(1.0, 1.0)
    assert need == 9.0 and 6.0 < need <= 10.0
