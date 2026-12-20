#!/usr/bin/env python3
"""R10 local integration run: live IoTronic + Lightning Rod + Crossplane Device + the
running SDIO management plane (systemd user units, integrated profile).

EVIDENCE LEVEL: integrated, single host (Ubuntu WSL2 + K3s). The "agents" are the
Ubuntu reference agents (scripts/sdio_ref_agent.py) on loopback WSS, NOT the Windows
A/B agents; no MQTT data moves. Not LAN evidence.

    env -u PYTHONPATH .venv/bin/python scripts/r10_evidence.py [--run-id ID]

Writes docs/report/evidence/r10/<run-id>/{results.json,timeline.log,agent-*.jsonl}.
A test is marked pass only if its checks were executed and held; anything not run
is recorded as "not-run". Faults injected (all local, all restored at the end):
Lightning Rod scaled 0/1, iotronic-conductor scaled 0/1, provider rollout restart,
management-plane unit restart, one disposable non-allowlisted Device.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
PY = str(ROOT / ".venv/bin/python")
ENV = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
CFG = Path.home() / ".config/sdio"
DOMAIN, RESOURCE, DEVICE = "intersection-b", "sensor-b", "sdio-r09-board-1"
ROGUE = "sdio-r10-rogue"
DEV = "devices.iot.s4t.crossplane.io"
URL, CA = "wss://sdio-mgmt.lab:8443/ws", str(CFG / "tls/ca.crt")
T0 = time.monotonic()
OUT: Path
RESULTS: list[dict[str, Any]] = []
RUN_ID = ""
LEVEL = "integrated, local host; reference agents on loopback, not Windows agents"


def write_results(complete: bool) -> None:
    """Written after every test, so an interrupted run keeps what it measured (complete=false)."""
    (OUT / "results.json").write_text(json.dumps({"run_id": RUN_ID, "level": LEVEL, "complete": complete,
                                                  "results": RESULTS}, indent=1, sort_keys=True, default=str))


# ------------------------------------------------------------------ helpers
def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} +{time.monotonic() - T0:7.1f}s {msg}"
    print(line, flush=True)
    with (OUT / "timeline.log").open("a") as fh:
        fh.write(line + "\n")


def sh(*argv: str, check: bool = True, timeout: float = 120) -> str:
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=ENV)
    if check and p.returncode != 0:
        raise RuntimeError(f"{argv[:4]} failed: {p.stderr.strip()[:300]}")
    return p.stdout


def op(*args: str, authid: str = "sdio-operator") -> tuple[bool, Any]:
    p = subprocess.run([PY, str(ROOT / "scripts/sdio_operator.py"), "--as", authid, *args],
                       capture_output=True, text=True, timeout=30, env=ENV)
    try:
        return p.returncode == 0, json.loads(p.stdout)
    except ValueError:
        return False, {"error": "cli", "message": (p.stderr or p.stdout).strip()[-300:]}


def status() -> dict[str, Any]:
    ok, s = op("status", DOMAIN, RESOURCE)
    return s if ok else {"error": s}


def flow(s: dict[str, Any]) -> dict[str, Any]:
    return (s.get("flows") or [{}])[0]


def wait(desc: str, pred: Callable[[], Any], timeout: float, every: float = 0.3) -> tuple[float, Any]:
    start = time.monotonic()
    while True:
        v = pred()
        if v:
            el = round(time.monotonic() - start, 1)
            log(f"  ok: {desc} after {el}s")
            return el, v
        if time.monotonic() - start > timeout:
            log(f"  TIMEOUT: {desc} (> {timeout}s)")
            return -1.0, None
        time.sleep(every)


def device_conditions(name: str = DEVICE) -> dict[str, Any]:
    d = json.loads(sh("kubectl", "get", DEV, name, "-o", "json"))
    c = {x["type"]: x["status"] for x in d.get("status", {}).get("conditions", [])}
    return {"uid": d["metadata"]["uid"], "board_uuid": d["spec"]["forProvider"].get("uuid"),
            "Ready": c.get("Ready"), "Synced": c.get("Synced")}


def scale(deploy: str, n: int, ns: str = "default") -> float:
    """Scale; for n=0 wait until the pod is really GONE (these upstream containers run a
    shell as PID 1 that ignores SIGTERM, so they keep serving for the 30 s grace period).
    Returns the monotonic time at which the fault is actually in effect."""
    sh("kubectl", "scale", f"deploy/{deploy}", "-n", ns, f"--replicas={n}")
    if n:
        sh("kubectl", "rollout", "status", f"deploy/{deploy}", "-n", ns, "--timeout=600s", timeout=620)
    else:
        sh("kubectl", "wait", "--for=delete", "pod", "-l", f"app={deploy}", "-n", ns, "--timeout=120s",
           check=False, timeout=130)
    return time.monotonic()


NODE_IP = ""


def iotronic_hits(board_uuid: str) -> int:
    """GETs for this board UUID made by the COORDINATOR (host traffic is SNAT'd to the node
    InternalIP; the provider and helper pods use pod IPs), from the API access log."""
    global NODE_IP
    if not NODE_IP:
        NODE_IP = sh("kubectl", "get", "nodes", "-o",
                     "jsonpath={.items[0].status.addresses[?(@.type=='InternalIP')].address}").strip()
    out = sh("kubectl", "exec", "-n", "default", "deploy/iotronic-conductor", "--", "sh", "-c",
             f"grep '^{NODE_IP} ' /var/log/iotronic/iotronic-api_access.log | grep -c '/v1/boards/{board_uuid}'",
             check=False)
    return int(out.strip() or 0)


def unit_restarts() -> dict[str, str]:
    return {u: sh("systemctl", "--user", "show", u, "-p", "NRestarts", "--value").strip()
            for u in ("sdio-crossbar", "sdio-coordinator", "sdio-reconciler")}


def units_active() -> bool:
    return sh("systemctl", "--user", "is-active", "sdio-crossbar", "sdio-coordinator", "sdio-reconciler",
              check=False).split() == ["active"] * 3


def ioflow_phase() -> str:
    return sh("kubectl", "get", "ioflow", "b-sensor-to-a-remote-1", "-n", "sdio",
              "-o", "jsonpath={.status.phase}/{.status.routeRevision}", check=False)


def record(name: str, kind: str, expected: str, checks: dict[str, bool], observed: dict[str, Any]) -> None:
    passed = bool(checks) and all(checks.values())
    RESULTS.append({"test": name, "kind": kind, "expected": expected, "result": "pass" if passed else "FAIL",
                    "checks": checks, "observed": observed})
    log(f"== {name}: PASS" if passed else f"== {name}: FAIL {[k for k, v in checks.items() if not v]}")
    write_results(complete=False)


# ------------------------------------------------------------------- agents
class Agent:
    """Ubuntu reference agent subprocess; events are timestamped on arrival."""

    def __init__(self, domain: str, *extra: str) -> None:
        self.domain, self.extra = domain, extra
        self.events: list[dict[str, Any]] = []
        self.proc: Optional[subprocess.Popen] = None

    def start(self) -> None:
        tk = (CFG / "secrets" / f"{self.domain}.ticket").read_text().strip()
        self.proc = subprocess.Popen(
            [PY, str(ROOT / "scripts/sdio_ref_agent.py"), "agent", "--url", URL, "--connect-host", "127.0.0.1",
             "--ca", CA, "--domain", self.domain, *self.extra],
            stdout=subprocess.PIPE, stderr=(OUT / f"agent-{self.domain}.stderr.log").open("a"), text=True, env={**ENV, "SDIO_TICKET": tk})
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc and self.proc.stdout
        with (OUT / f"agent-{self.domain}.jsonl").open("a") as fh:
            for line in self.proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                ev["t"] = round(time.monotonic() - T0, 2)
                self.events.append(ev)
                fh.write(json.dumps(ev, sort_keys=True) + "\n")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)

    def active(self, role: str) -> Optional[int]:
        """Revision this agent currently holds for ``role`` (from its last state event)."""
        for ev in reversed(self.events):
            if ev.get("event") == "state":
                for a in ev.get("active", []):
                    if a["role"] == role:
                        return int(a["revision"])
                return None
        return None


def configured(s: Optional[dict] = None) -> Any:
    s = s or status()
    f = flow(s)
    return f.get("configured") and f.get("route_revision")


# -------------------------------------------------------------------- tests
def main() -> int:
    global OUT, RUN_ID
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    a = ap.parse_args()
    RUN_ID = a.run_id
    OUT = ROOT / "docs/report/evidence/r10" / a.run_id
    OUT.mkdir(parents=True, exist_ok=False)  # never write into an existing (preserved) run
    log(f"R10 run {a.run_id} (integrated, local host; reference agents, not Windows agents)")

    pre = {"units_active": units_active(), "restarts": unit_restarts(),
           "profile": re.search(r'run_profile = "(\w+)"', (CFG / "management.toml").read_text()).group(1),
           "device": device_conditions()}
    log(f"preconditions {json.dumps(pre)}")
    assert pre["units_active"] and pre["profile"] == "integrated", "management plane not ready"
    board = pre["device"]["board_uuid"]
    ok, lst = op("list")
    if not any(m["resource_id"] == RESOURCE for m in lst.get("mappings", [])):
        op("set", DOMAIN, RESOURCE, DEVICE)

    agents = [Agent("intersection-a", "--local", "remote-input-1", "remote-input-2"),
              Agent("intersection-b", "--export", RESOURCE)]
    rogue_created = False
    finished = False
    try:
        for ag in agents:
            ag.start()

        # T1 authorized lookup + T3 online detection (+ flow state follows)
        log("T1/T3 authorized lookup, online board")
        el, s = wait("eligible + online", lambda: (lambda s: s if s.get("eligible") and
                                                   s.get("operational_state") == "online" else None)(status()), 30)
        el2, rev1 = wait("flow configured (both reference agents ACKed)", configured, 60)
        s = status()
        record("authorized device lookup", "integration (live IoTronic)", "successful",
               {"lookup ok": "error" not in s, "mapping is the allowlisted Device": s.get("mapping", {}).get(
                   "external_board_id") == board},
               {k: s.get(k) for k in ("provisioning_state", "operational_state", "eligible", "mapping")})
        record("online board detection", "integration (live IoTronic)", "reports online",
               {"operational online": s.get("operational_state") == "online",
                "provisioning ready": s.get("provisioning_state") == "ready", "eligible": bool(s.get("eligible")),
                "flow configured": bool(rev1)},
               {"flow": flow(s), "ioflow": ioflow_phase(), "time_to_configured_s": el2})

        # T2 unauthorized lookups are rejected before IoTronic
        log("T2 unauthorized lookups")
        manifest = {"apiVersion": "iot.s4t.crossplane.io/v1alpha1", "kind": "Device",
                    "metadata": {"name": ROGUE, "labels": {"sdio.local/purpose": "r10-rogue"}},
                    "spec": {"deletionPolicy": "Delete", "forProvider": {
                        "name": ROGUE, "code": "SDIO-R10-" + os.urandom(8).hex().upper(), "type": "virtual",
                        "location": [{"latitude": "0", "longitude": "0", "altitude": "0"}]}}}
        subprocess.run(["kubectl", "apply", "-f", "-"], input=json.dumps(manifest), text=True, check=True,
                       capture_output=True, env=ENV)
        rogue_created = True
        _, rogue_uuid = wait("rogue Device got a board UUID", lambda: device_conditions(ROGUE)["board_uuid"], 120)
        before = iotronic_hits(rogue_uuid)
        r_unmapped = op("status", DOMAIN, "camera-9")
        r_recon = op("status", DOMAIN, RESOURCE, authid="sdio-reconciler")
        r_rogue_dev = op("set", "intersection-b", "camera-9", ROGUE)
        r_rogue_board = op("set", DOMAIN, RESOURCE, DEVICE, "--board-id", rogue_uuid)
        agent_call = asyncio.run(agent_calls_operator())
        time.sleep(5)  # > 2 observer cycles
        after = iotronic_hits(rogue_uuid)
        positive = iotronic_hits(board)
        rbac = sh("kubectl", "--kubeconfig", str(CFG / "kube/board-reader.kubeconfig"), "auth", "can-i", "get",
                  f"{DEV}/{ROGUE}", check=False).strip()
        record("unauthorized device lookup", "integration (live router + coordinator + IoTronic log)",
               "rejected before reaching IoTronic",
               {"unmapped resource rejected": (not r_unmapped[0]) and r_unmapped[1]["error"] == "sdio.error.denied",
                "reconciler denied by router": (not r_recon[0]) and r_recon[1]["error"] == "wamp.error.not_authorized",
                "agent denied by router": agent_call == "wamp.error.not_authorized",
                "non-allowlisted Device rejected": (not r_rogue_dev[0]) and "allowlist" in r_rogue_dev[1]["message"],
                "foreign board id rejected": (not r_rogue_board[0]) and "does not match" in r_rogue_board[1]["message"],
                "zero IoTronic GETs for the rogue board": after == before == 0,
                "board-reader SA cannot read rogue Device": rbac == "no",
                "positive control: authorized board is queried": positive > 0},
               {"unmapped": r_unmapped[1], "reconciler": r_recon[1], "agent": agent_call,
                "rogue_device": r_rogue_dev[1], "rogue_board_id": r_rogue_board[1],
                "iotronic_gets_rogue_before_after": [before, after], "iotronic_gets_authorized_board": positive,
                "rbac_can_i_get_rogue": rbac})

        # T6 invalid mapping rejected safely
        log("T6 invalid mapping")
        r_missing = op("set", DOMAIN, RESOURCE, "does-not-exist")
        r_badid = op("set", DOMAIN, RESOURCE, DEVICE, "--board-id", "00000000-0000-0000-0000-000000000000")
        r_malformed = op("set", DOMAIN, RESOURCE, DEVICE, "--board-id", "../../v1/boards")
        _, lst = op("list")
        s = status()
        record("invalid board mapping", "integration (live coordinator)", "rejected safely",
               {"unknown Device rejected": not r_missing[0], "wrong board id rejected": not r_badid[0],
                "malformed board id rejected": not r_malformed[0],
                "existing mapping unchanged": [m["external_board_id"] for m in lst["mappings"]] == [board],
                "still eligible": bool(s.get("eligible")), "flow still configured": bool(configured(s))},
               {"unknown_device": r_missing[1], "wrong_id": r_badid[1], "malformed": r_malformed[1],
                "mappings": lst["mappings"]})

        # T4 offline detection although Ready=True
        log("T4 offline: Lightning Rod scaled to 0")
        rev_before = configured()
        t_cmd = time.monotonic()
        t_fault = scale("lightning-rod-r09", 0)
        log(f"  Lightning Rod pod gone {round(t_fault - t_cmd, 1)}s after scale-down (SIGTERM ignored upstream)")
        el_off, s_off = wait("operational offline", lambda: (lambda s: s if s.get("operational_state") == "offline"
                                                             else None)(status()), 180)
        dev_off = device_conditions()
        el_inel = round(time.monotonic() - t_fault, 1) if s_off and not s_off.get("eligible") else None
        el_cut, _ = wait("B source grant gone", lambda: agents[1].active("source") is None, 30)
        s4 = status()
        record("offline board detection", "integration (live IoTronic)", "reports offline despite Ready=True",
               {"operational offline": bool(s_off), "Device still Ready=True": dev_off["Ready"] == "True",
                "not eligible": not s4.get("eligible"), "B source grant removed": el_cut >= 0,
                "flow not configured": not flow(s4).get("configured")},
               {"seconds_scale_to_pod_gone": round(t_fault - t_cmd, 1),
                "seconds_pod_gone_to_offline": round(el_off, 1), "seconds_pod_gone_to_ineligible": el_inel,
                "seconds_offline_to_source_cut": el_cut, "device": dev_off,
                "status": {k: s4.get(k) for k in ("provisioning_state", "operational_state", "eligible",
                                                  "last_status", "epoch")}, "flow": flow(s4), "ioflow": ioflow_phase()})

        # T7 board reconnection
        log("T7 reconnection: Lightning Rod scaled to 1")
        t_fault = time.monotonic()
        scale("lightning-rod-r09", 1)
        el_on, _ = wait("operational online again", lambda: status().get("operational_state") == "online", 180)
        el_cfg, rev2 = wait("flow configured again", configured, 90)
        record("board reconnection", "integration (live IoTronic)", "operational state recovers",
               {"online again": el_on >= 0, "eligible again": bool(status().get("eligible")),
                "flow configured again": bool(rev2), "new route revision": bool(rev2) and rev2 > rev_before},
               {"seconds_restore_to_online": round(time.monotonic() - t_fault, 1) if el_on >= 0 else None,
                "seconds_online_to_configured": el_cfg, "revision_before": rev_before, "revision_after": rev2})

        # T5 IoTronic API unavailable
        log("T5 IoTronic API unavailable: iotronic-conductor scaled to 0")
        r_before = unit_restarts()
        t_cmd = time.monotonic()
        t_fault = scale("iotronic-conductor", 0)
        log(f"  conductor pod gone {round(t_fault - t_cmd, 1)}s after scale-down")
        el_soft, s_soft = wait("soft failure, operational unknown",
                               lambda: (lambda s: s if s.get("last_observation") == "soft_failure" else None)(status()), 30)
        el_exp, _ = wait("evidence expired -> not eligible", lambda: not status().get("eligible"), 30)
        el_cut5, _ = wait("B source grant gone", lambda: agents[1].active("source") is None, 30)
        coord_ok = units_active() and unit_restarts() == r_before
        s5 = status()
        scale("iotronic-conductor", 1)
        el_back, _ = wait("online again after API restore", lambda: status().get("operational_state") == "online", 240)
        el_cfg5, rev3 = wait("flow configured again", configured, 90)
        record("IoTronic API unavailable", "integration (live; conductor stopped)", "controlled failure",
               {"soft failure observed": bool(s_soft), "operational unknown": (s_soft or {}).get("operational_state") == "unknown",
                "evidence expired (fail closed)": el_exp >= 0, "source grant removed": el_cut5 >= 0,
                "coordinator stayed up, no restarts": coord_ok, "recovered online": el_back >= 0,
                "flow configured again": bool(rev3)},
               {"seconds_scale_to_pod_gone": round(t_fault - t_cmd, 1),
                "seconds_pod_gone_to_soft_failure": el_soft, "seconds_soft_to_ineligible": el_exp,
                "status_during": {k: s5.get(k) for k in ("operational_state", "provisioning_state",
                                                         "last_observation_detail", "eligible", "last_status")},
                "seconds_restore_to_online": el_back, "revision_after": rev3})

        # T8 provider restart
        log("T8 provider restart")
        dev_before = device_conditions()
        rev_b = configured()
        sh("kubectl", "rollout", "restart", "deploy/provider-s4t", "-n", "sdio-s4t-provider")
        sh("kubectl", "rollout", "status", "deploy/provider-s4t", "-n", "sdio-s4t-provider", "--timeout=180s", timeout=200)
        time.sleep(75)  # 2.5 provider poll intervals
        boards = json.loads(sh(str(ROOT / "scripts/s4t_api.sh"), "boards"))["boards"]
        named = [b for b in boards if b["name"] == DEVICE]
        dev_after = device_conditions()
        s8 = status()
        record("provider restart", "integration (live provider)", "no unintended duplicate resources",
               {"one board with that name": len(named) == 1, "same board UUID": dev_after["board_uuid"] == dev_before["board_uuid"],
                "same Device UID": dev_after["uid"] == dev_before["uid"],
                "still eligible": bool(s8.get("eligible")), "no route churn": configured(s8) == rev_b},
               {"boards_named": len(named), "devices_total": len(json.loads(sh("kubectl", "get", DEV, "-o", "json"))["items"]),
                "device_before": dev_before, "device_after": dev_after, "revision": [rev_b, configured(s8)]})

        # T9 management plane restart
        log("T9 management plane restart (sdio-crossbar -> coordinator -> reconciler)")
        rev_m = configured()
        t_fault = time.monotonic()
        sh("systemctl", "--user", "restart", "sdio-crossbar", "sdio-coordinator", "sdio-reconciler")
        el_units, _ = wait("all units active", units_active, 60)
        for ag in agents:  # the reference agent has no reconnect logic: restart it at once, so its
            ag.stop()      # register retry covers the window before the coordinator re-registers
            ag.start()
        # is-active is true at exec (Type=simple); measure when the coordinator answers over WAMP
        el_coord, _ = wait("coordinator answering (operator status ok)", lambda: "error" not in status(), 60)
        el_elig, _ = wait("board eligible again (fresh evidence after restart)",
                          lambda: status().get("eligible"), 60)
        el_cfg9, rev4 = wait("flow configured again", configured, 90)
        el_io, _ = wait("reconciler resumed (IOFlow Configured at new revision)",
                        lambda: ioflow_phase() == f"Configured/{rev4}", 60)
        record("management plane restart", "integration (live systemd units)", "services recover and resume reconciliation",
               {"units active": el_units >= 0, "eligible again": el_elig >= 0, "flow configured again": bool(rev4),
                "new revision after restart": bool(rev4) and rev4 > rev_m, "IOFlow status updated by reconciler": el_io >= 0},
               {"seconds_to_units_active": el_units, "seconds_to_coordinator_answering": el_coord, "seconds_to_eligible": el_elig, "seconds_to_configured": el_cfg9,
                "revision": [rev_m, rev4], "ioflow": ioflow_phase(),
                "seconds_total": round(time.monotonic() - t_fault, 1)})
        finished = True
    finally:
        for ag in agents:
            ag.stop()
        for d in ("lightning-rod-r09", "iotronic-conductor"):
            try:
                scale(d, 1)
            except Exception as exc:  # noqa: BLE001
                log(f"restore {d} failed: {exc}")
        if rogue_created:
            sh("kubectl", "delete", DEV, ROGUE, "--wait=true", check=False, timeout=180)
            log("rogue Device deleted (board removed by deletionPolicy Delete)")
        RESULTS.append({"test": "Ubuntu/WSL restart (linger)", "kind": "not executed",
                        "expected": "units start at boot", "result": "not-run",
                        "observed": {"reason": "run scripts/r10_linger_evidence.py after `wsl --shutdown` + restart"}})
        write_results(complete=finished)
        log("summary: " + ", ".join(f"{r['test']}={r['result']}" for r in RESULTS))
    return 0 if all(r["result"] in ("pass", "not-run") for r in RESULTS) else 1


async def agent_calls_operator() -> str:
    from federation.contracts import PROC_OP_BOARD_STATUS
    from sdio_ref_agent import connect
    tk = (CFG / "secrets/intersection-b.ticket").read_text().strip()
    s, _ = await connect(URL, CA, "intersection-b", tk, connect_host="127.0.0.1")
    try:
        await s.call(PROC_OP_BOARD_STATUS, {"domain_id": DOMAIN, "resource_id": RESOURCE})
        return "ALLOWED"
    except Exception as exc:  # noqa: BLE001
        return getattr(exc, "error", repr(exc))
    finally:
        s.leave()
        await asyncio.sleep(0.1)


if __name__ == "__main__":
    raise SystemExit(main())
