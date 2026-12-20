"""HOST-MODE: real Crossbar router + coordinator + reference agents on THIS host.

Loopback WSS on a free port and a Unix service socket, with THROWAWAY test
credentials generated into a temp dir and deleted afterwards. Nothing binds
a LAN address. Contract: sdio-spec-v1 (spec §8 URIs and payloads).
NOT R01-R10, LAN, Windows or provider evidence.

    .venv/bin/python -m pytest -p no:cacheprovider -q -m hostmode tests/hostmode
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

import importlib.util

# Do NOT import crossbar here: it selects Twisted for txaio, which breaks the
# asyncio autobahn clients used by these tests.
if importlib.util.find_spec("autobahn") is None or importlib.util.find_spec("crossbar") is None:
    pytest.skip("autobahn/crossbar not installed (use the project .venv)", allow_module_level=True)

pytestmark = pytest.mark.hostmode

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
CROSSBAR = str(Path(PY).with_name("crossbar"))
sys.path.insert(0, str(ROOT / "scripts"))
from sdio_ref_agent import connect  # noqa: E402

HOST = "sdio-mgmt.lab"
FLOW = "hostmode-flow-1"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def _wait(pred, timeout: float, what: str) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {what}")


class Stack:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sdio-hm-"))
        os.chmod(self.dir, 0o700)
        self.port = _free_port()
        self.procs: list[subprocess.Popen] = []
        self.tickets = {k: secrets.token_urlsafe(32) for k in
                        ("INTERSECTION_A", "INTERSECTION_B", "COORDINATOR", "RECONCILER", "OPERATOR")}
        self.env = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
                    **{f"SDIO_TICKET_{k}": v for k, v in self.tickets.items()}}
        self.sock = self.dir / "run" / "cb.sock"
        self.url = f"wss://{HOST}:{self.port}/ws"
        self.ca = str(self.dir / "tls" / "ca.crt")

    # ----------------------------------------------------------- lifecycle
    def start(self) -> None:
        d = self.dir
        for sub in ("ca", "tls", "run", "node", "state"):
            (d / sub).mkdir(mode=0o700)
        _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
                 "-subj", "/CN=SDIO hostmode throwaway CA", "-keyout", str(d / "ca/ca.key"), "-out", self.ca,
                 "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                 "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        _openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", f"/CN={HOST}",
                 "-keyout", str(d / "tls/server.key"), "-out", str(d / "tls/server.csr"))
        ext = d / "tls/ext.cnf"
        ext.write_text(f"subjectAltName=DNS:{HOST}\nextendedKeyUsage=serverAuth\n"
                       "keyUsage=critical,digitalSignature\nbasicConstraints=critical,CA:FALSE\n")
        _openssl("x509", "-req", "-in", str(d / "tls/server.csr"), "-CA", self.ca, "-CAkey", str(d / "ca/ca.key"),
                 "-CAcreateserial", "-days", "1", "-out", str(d / "tls/server.crt"), "-extfile", str(ext))
        subprocess.run([PY, str(ROOT / "scripts/render_crossbar_config.py"), "--bind-ip", "127.0.0.1",
                        "--host-mode-loopback-only", "--port", str(self.port), "--tls-dir", str(d / "tls"),
                        "--socket", str(self.sock), "--out", str(d / "node/config.json")],
                       check=True, capture_output=True, env=self.env)
        (d / "management.toml").write_text(
            '[profile]\nrun_profile = "isolated"\n'
            f'[wamp]\nrealm = "sdio"\ncoordinator_transport = "unix:{self.sock}"\n'
            'authid = "sdio-coordinator"\nticket_env = "SDIO_TICKET_COORDINATOR"\n'
            f'[sqlite]\npath = "{d}/state/coordinator.sqlite3"\n'
            '[coordinator]\ntick_interval_s = 0.5\n')
        self._spawn("crossbar", [CROSSBAR, "start", "--cbdir", str(d / "node")])
        _wait(lambda: self.sock.exists() and self._port_open(), 30, "crossbar listeners")
        self._spawn("coordinator", [PY, "-m", "federation.super_broker.main", "--config",
                                    str(d / "management.toml"), "--init"])
        _wait(lambda: "coordinator ready" in self.log("coordinator"), 20, "coordinator ready")

    def _port_open(self) -> bool:
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", self.port)) == 0

    def _spawn(self, name: str, argv: list[str]) -> subprocess.Popen:
        fh = open(self.dir / f"{name}.log", "w")
        p = subprocess.Popen(argv, stdout=fh, stderr=subprocess.STDOUT, env=self.env, cwd=self.dir,
                             start_new_session=True)
        self.procs.append(p)
        return p

    def spawn_agent(self, domain: str, *extra: str) -> subprocess.Popen:
        env_key = "SDIO_TICKET_" + domain.upper().replace("-", "_")
        self.env["SDIO_TICKET"] = self.tickets[env_key[len("SDIO_TICKET_"):]]
        p = self._spawn(f"agent-{domain}", [PY, str(ROOT / "scripts/sdio_ref_agent.py"), "agent", "--url", self.url,
                                            "--connect-host", "127.0.0.1", "--ca", self.ca, "--domain", domain,
                                            "--poll-interval", "0.5", *extra])
        self.env.pop("SDIO_TICKET")
        return p

    def log(self, name: str) -> str:
        p = self.dir / f"{name}.log"
        return p.read_text() if p.exists() else ""

    def events(self, name: str) -> list[dict]:
        out = []
        for line in self.log(name).splitlines():
            if line.startswith("{"):
                out.append(json.loads(line))
        return out

    def stop(self) -> None:
        for p in reversed(self.procs):
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        shutil.rmtree(self.dir, ignore_errors=True)  # throwaway creds deleted

    # ------------------------------------------------------------ clients
    async def join(self, authid: str, ticket: str | None = None, *, url: str | None = None,
                   ca: str | None = "default", connect_host: str | None = "127.0.0.1"):
        key = authid.upper().replace("-", "_").replace("SDIO_", "")
        return await connect(url or self.url, self.ca if ca == "default" else ca, authid,
                             ticket if ticket is not None else self.tickets[key], timeout=5,
                             connect_host=connect_host)


@pytest.fixture(scope="module")
def stack():
    s = Stack()
    try:
        s.start()
        yield s
    finally:
        s.stop()


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------- tests
def test_crossbar_own_validator_accepts_rendered_config(stack):
    out = subprocess.run([PY, str(ROOT / "scripts/crossbar_check.py"), str(stack.dir / "node/config.json")],
                         capture_output=True, text=True, env=stack.env)
    assert out.returncode == 0, out.stdout


def test_wss_listener_is_loopback_only(stack):
    out = subprocess.run(["ss", "-ltnH", f"sport = :{stack.port}"], capture_output=True, text=True).stdout
    assert out.strip() and all("127.0.0.1:" in line for line in out.strip().splitlines()), out


@pytest.mark.parametrize("domain", ["intersection-a", "intersection-b"])
def test_probe_allowed_and_denied_matrix(stack, domain):
    env = {**stack.env, "SDIO_TICKET": stack.tickets[domain.upper().replace("-", "_")]}
    out = subprocess.run([PY, str(ROOT / "scripts/sdio_ref_agent.py"), "probe", "--url", stack.url,
                          "--connect-host", "127.0.0.1", "--ca", stack.ca, "--domain", domain],
                         capture_output=True, text=True, env=env, timeout=60)
    res = json.loads(out.stdout.strip().splitlines()[-1])
    failed = [c for c in res["checks"] if not c["pass"]]
    assert res["passed"] and not failed, failed
    assert len(res["checks"]) >= 21


def test_refused_joins(stack, tmp_path):
    rogue = tmp_path / "rogue.crt"
    _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
             "-subj", "/CN=rogue", "-keyout", str(tmp_path / "rogue.key"), "-out", str(rogue))
    t = stack.tickets
    cases = [
        ("wrong ticket", dict(authid="intersection-b", ticket="nope")),
        ("A ticket as B", dict(authid="intersection-b", ticket=t["INTERSECTION_A"])),
        ("coordinator over WSS", dict(authid="sdio-coordinator")),
        ("reconciler over WSS", dict(authid="sdio-reconciler")),
        ("operator over WSS", dict(authid="sdio-operator")),
        ("agent over service socket", dict(authid="intersection-b", url=f"unix:{stack.sock}", ca=None,
                                           connect_host=None)),
        ("IP instead of DNS name", dict(authid="intersection-b", url=f"wss://127.0.0.1:{stack.port}/ws",
                                        connect_host=None)),
        ("untrusted CA", dict(authid="intersection-b", ca=str(rogue))),
        ("unknown authid", dict(authid="intersection-c", ticket="x")),
    ]

    async def attempt(kw):
        try:
            s, d = await stack.join(**kw)
        except BaseException as exc:  # noqa: BLE001
            return f"refused: {type(exc).__name__}"
        s.leave()
        return f"JOINED as {d.authrole}"

    results = {name: run(attempt(kw)) for name, kw in cases}
    assert all(v.startswith("refused") for v in results.values()), results


def test_route_lifecycle_destination_first_no_overlap_cleanup(stack):
    stack.spawn_agent("intersection-a", "--local", "remote-input-1", "remote-input-2")
    stack.spawn_agent("intersection-b", "--export", "sensor-b")
    _wait(lambda: any(e["event"] == "registered" for e in stack.events("agent-intersection-a"))
          and any(e["event"] == "registered" for e in stack.events("agent-intersection-b")), 20, "agents registered")

    def flow(gen: int, target: str, **kw) -> dict:
        return {"flow_uid": FLOW, "generation": gen, "source_domain": "intersection-b", "source_resource": "sensor-b",
                "destination_domain": "intersection-a", "destination_target": target, **kw}

    async def scenario() -> None:
        s, _ = await stack.join("sdio-reconciler", url=f"unix:{stack.sock}", ca=None, connect_host=None)
        seq = 0

        async def sync(*intents):
            nonlocal seq
            seq += 1
            return await s.call("sdio.coordinator.v1.sync_intents",
                                {"epoch": "hostmode", "seq": seq, "full": True, "intents": list(intents)})

        async def until(pred, timeout, what, intents):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                st = (await sync(*intents))["statuses"][FLOW]
                if pred(st):
                    return st
                await asyncio.sleep(0.5)
            raise AssertionError(f"timeout: {what}: {st}")

        # reconciler may not call agent-facing procedures
        for uri in ("sdio.domain.a.poll", "sdio.domain.b.register"):
            with pytest.raises(Exception) as ei:
                await s.call(uri, {})
            assert getattr(ei.value, "error", "") == "wamp.error.not_authorized"

        st = await until(lambda x: x["configured"], 15, "configured rev 1", [flow(1, "remote-input-1")])
        assert st["route_revision"] == 1
        await asyncio.sleep(3)  # several renewals
        st = (await sync(flow(1, "remote-input-1")))["statuses"][FLOW]
        assert st["route_revision"] == 1 and st["configured"], "renewal must not churn revisions"

        st = await until(lambda x: x["configured"] and x["route_revision"] == 2, 20, "retarget rev 2",
                         [flow(2, "remote-input-2")])
        assert st["generation"] == 2

        st = await until(lambda x: x["cleanup_complete"], 20, "cleanup",
                         [flow(2, "remote-input-2", deleting=True)])
        s.leave()

    run(scenario())

    for name, role in (("agent-intersection-a", "destination"), ("agent-intersection-b", "source")):
        ev = [e for e in stack.events(name) if e["event"] in ("install", "removed") and e.get("role") == role]
        seq = [(e["event"], e["revision"]) for e in ev]
        assert seq == [("install", 1), ("removed", 1), ("install", 2), ("removed", 2)], (name, seq)
    a = {(e["event"], e["revision"]): e["t"] for e in stack.events("agent-intersection-a") if e["event"] == "install"}
    b = {(e["event"], e["revision"]): e["t"] for e in stack.events("agent-intersection-b") if e["event"] == "install"}
    assert a[("install", 1)] < b[("install", 1)] and a[("install", 2)] < b[("install", 2)], "destination first"


def test_snapshot_correlated_and_authorized(stack):
    """Spec §8.1: snapshot -> coordinator authorizes -> source read_local {resource_id,
    request_id} -> {request_id, observation} or {request_id, error}. Uses B's reference
    agent (still running from the lifecycle test) as the source."""
    import uuid

    async def scenario():
        s, _ = await stack.join("intersection-a")
        try:
            reg = await s.call("sdio.domain.a.register", {"agent_instance": str(uuid.uuid4()), "resources": [
                {"id": "input-upstream-traffic", "kind": "controller-input", "capability": "vehicle-count",
                 "schema": "traffic.observation.v1", "slot": "upstream-traffic", "export": False}]})
            sid = reg["session_id"]
            await s.call("sdio.domain.a.poll", {"session_id": sid, "sensor_health": [], "route_health": []})
            rid = str(uuid.uuid4())
            r = await s.call("sdio.domain.a.snapshot", {"session_id": sid, "source_domain": "intersection-b",
                                                         "resource_id": "sensor-b", "request_id": rid})
            assert r["request_id"] == rid and r["observation"]["resource_id"] == "sensor-b", r
            assert r["observation"]["domain_id"] == "intersection-b" and "error" not in r
            for bad in ({"source_domain": "intersection-b", "resource_id": "nope"},
                        {"source_domain": "intersection-a", "resource_id": "input-upstream-traffic"}):
                rid = str(uuid.uuid4())
                out = await s.call("sdio.domain.a.snapshot", {"session_id": sid, "request_id": rid, **bad})
                assert out == {"request_id": rid, "error": {"code": "sdio.error.denied", "message": None}}, out
            with pytest.raises(Exception) as ei:   # provisional payload is invalid now
                await s.call("sdio.domain.a.snapshot", {"source_domain": "intersection-b",
                                                         "source_resource": "sensor-b", "correlation_id": "x"})
            assert getattr(ei.value, "error", "") == "sdio.error.invalid"
        finally:
            s.leave()
    run(scenario())


def test_operator_role_boundaries_on_real_router(stack):
    """Host-mode (real Crossbar, isolated profile): operator calls work only for the
    operator principal on the service socket; agents and the reconciler are denied
    by the ROUTER; in the isolated profile mappings cannot be set at all."""
    from federation.contracts import COORDINATOR_CALLABLE_BY_OPERATOR, PROC_OP_LIST_BOARD_MAPPINGS, \
        PROC_OP_SET_BOARD_MAPPING

    async def go():
        sock = dict(url=f"unix:{stack.sock}", ca=None, connect_host=None)
        out = {}
        op, _ = await stack.join("sdio-operator", **sock)
        out["list"] = await op.call(PROC_OP_LIST_BOARD_MAPPINGS, {})
        try:
            await op.call(PROC_OP_SET_BOARD_MAPPING, {"domain_id": "intersection-b", "resource_id": "sensor-b",
                                                      "device": "sdio-r09-board-1"})
            out["set"] = "allowed"
        except Exception as exc:  # noqa: BLE001
            out["set"] = getattr(exc, "error", repr(exc))
        op.leave()
        denied = {}
        for authid, kw in (("sdio-reconciler", sock), ("intersection-b", {})):
            s, _ = await stack.join(authid, **kw)
            for proc in sorted(COORDINATOR_CALLABLE_BY_OPERATOR):
                try:
                    await s.call(proc, {"domain_id": "intersection-b", "resource_id": "sensor-b", "device": "x"})
                    denied[(authid, proc)] = "ALLOWED"
                except Exception as exc:  # noqa: BLE001
                    denied[(authid, proc)] = getattr(exc, "error", repr(exc))
            s.leave()
        await asyncio.sleep(0.2)
        return out, denied

    out, denied = run(go())
    assert out["list"] == {"profile": "isolated", "mappings": []}
    assert out["set"] == "sdio.error.denied"
    assert denied and all(v == "wamp.error.not_authorized" for v in denied.values()), denied
