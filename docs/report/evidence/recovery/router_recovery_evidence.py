#!/usr/bin/env python3
"""Router (Crossbar) recovery run: the coordinator and reconciler must reconnect by themselves.

EVIDENCE LEVEL: integrated, single host (Ubuntu WSL2 + K3s, integrated profile). The agents are the
Ubuntu reference agents, NOT the Windows agents, and no MQTT data moves. The reference agent has no
reconnect logic, so it is restarted once the router socket is back (as in r10_evidence.py T9);
the Windows agents reconnect by themselves.

    env -u PYTHONPATH .venv/bin/python docs/report/evidence/recovery/router_recovery_evidence.py --run-id ID

Scenarios: S1 `systemctl --user restart sdio-crossbar`; S2 SIGKILL of Crossbar (systemd restarts it);
S3 Crossbar stopped 20 s (> the 10 s longest lease), then started.
Pass requires, for each: coordinator and reconciler keep their PIDs and NRestarts (in-process
reconnect), the coordinator logs a rejoin and never a second "coordinator ready", the IOFlow
reports ManagementUnreachable while the router is down (S3: Degraded, dataFresh=false), and the
flow is Configured again on a new revision.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path("/home/ellen/DS/sdio-federated-iot")
sys.path.insert(0, str(ROOT / "scripts"))
import r10_evidence as R  # noqa: E402

LOGS = Path.home() / ".local/state/sdio/logs"
SOCK = Path("/run/user/1000/sdio/crossbar.sock")


def unit(u: str, prop: str) -> str:
    return R.sh("systemctl", "--user", "show", u, "-p", prop, "--value").strip()


def procs() -> dict:
    return {u: {"pid": unit(u, "MainPID"), "restarts": unit(u, "NRestarts")}
            for u in ("sdio-coordinator", "sdio-reconciler")}


def log_lines(name: str, start: int) -> list[str]:
    return (LOGS / f"{name}.log").read_text(errors="replace").splitlines()[start:]


def log_len(name: str) -> int:
    return len((LOGS / f"{name}.log").read_text(errors="replace").splitlines())


class IOFlowWatch:
    """Polls the IOFlow status (K8s stays up during a router fault)."""

    def __init__(self) -> None:
        self.seen: list[tuple[float, dict]] = []
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        last = None
        while not self._stop.is_set():
            out = R.sh("kubectl", "get", "ioflow", "b-sensor-to-a-remote-1", "-n", "sdio", "-o", "json", check=False)
            try:
                st = json.loads(out).get("status", {})
            except ValueError:
                st = {}
            cond = next((c for c in st.get("conditions", []) if c.get("type") == "ManagementUnreachable"), {})
            cur = {"phase": st.get("phase"), "rev": st.get("routeRevision"), "fresh": st.get("dataFresh"),
                   "unreachable": cond.get("status"), "reason": st.get("reason")}
            if cur != last:
                self.seen.append((round(time.monotonic() - R.T0, 2), cur))
                R.log(f"  ioflow {cur}")
                last = cur
            time.sleep(0.3)

    def since(self, t: float) -> list[dict]:
        return [s for (tt, s) in self.seen if tt >= t]

    def stop(self) -> None:
        self._stop.set()


def scenario(name: str, fault, restore, agents: list, watch: IOFlowWatch, expect_degraded: bool) -> None:
    R.log(f"{name}")
    before = procs()
    coord0, rec0 = log_len("coordinator"), log_len("reconciler")
    rev0 = R.configured()
    t_fault = time.monotonic()
    t_rel = round(t_fault - R.T0, 2)
    fault()
    if restore:
        restore()
    el_sock, _ = R.wait("router socket back", SOCK.exists, 200)
    el_rejoin, _ = R.wait("coordinator rejoined (log)", lambda: any("coordinator rejoined router" in ln
                                                                     for ln in log_lines("coordinator", coord0)), 60)
    el_rjoin, _ = R.wait("reconciler joined again (log)", lambda: any("reconciler joined" in ln
                                                                      for ln in log_lines("reconciler", rec0)), 60)
    for ag in agents:      # reference agents only: no reconnect logic of their own
        ag.stop()
        ag.start()
    el_cfg, rev1 = R.wait("flow configured again", R.configured, 90)
    R.wait("IOFlow Configured with ManagementUnreachable=False", lambda: any(
        s["phase"] == "Configured" and s["unreachable"] == "False" and s["rev"] == rev1
        for s in watch.since(t_rel)), 30)
    after = procs()
    coord_new, rec_new = log_lines("coordinator", coord0), log_lines("reconciler", rec0)
    statuses = watch.since(t_rel)
    checks = {
        "coordinator same PID": before["sdio-coordinator"]["pid"] == after["sdio-coordinator"]["pid"],
        "reconciler same PID": before["sdio-reconciler"]["pid"] == after["sdio-reconciler"]["pid"],
        "no systemd restart of coordinator/reconciler": before == after,
        "coordinator rejoined": el_rejoin >= 0,
        "single ticker (no second 'coordinator ready')": not any("coordinator ready" in ln for ln in coord_new),
        "reconciler rejoined": el_rjoin >= 0,
        "IOFlow reported ManagementUnreachable": any(s["unreachable"] == "True" for s in statuses),
        "flow configured on a new revision": bool(rev1) and bool(rev0) and rev1 > rev0,
    }
    if expect_degraded:
        checks["IOFlow Degraded with dataFresh=false during the outage"] = any(
            s["phase"] == "Degraded" and s["fresh"] is False for s in statuses)
    R.record(name, "integration (live Crossbar + coordinator + reconciler + K3s; reference agents)",
             "in-process reconnect, honest IOFlow status, flow back on a new revision", checks,
             {"procs_before": before, "procs_after": after, "revision_before": rev0, "revision_after": rev1,
              "seconds_fault_to_socket": round(el_sock + 0, 2), "seconds_to_coordinator_rejoin_after_socket": el_rejoin,
              "seconds_to_reconciler_rejoin_after_coordinator": el_rjoin,
              "seconds_agents_restart_to_configured": el_cfg, "ioflow_statuses": statuses,
              "coordinator_log": [ln[:200] for ln in coord_new if "sdio.coordinator" in ln][:12],
              "reconciler_log": [ln[:200] for ln in rec_new if "sdio.reconciler" in ln][:12]})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    a = ap.parse_args()
    R.RUN_ID = a.run_id
    R.LEVEL = "integrated, local host; reference agents on loopback, not Windows agents; no MQTT data"
    R.OUT = ROOT / "docs/report/evidence/recovery" / a.run_id
    R.OUT.mkdir(parents=True, exist_ok=False)
    R.log(f"router recovery run {a.run_id} ({R.LEVEL})")
    R.log(f"preconditions units_active={R.units_active()} procs={json.dumps(procs())}")
    agents = [R.Agent("intersection-a", "--local", "upstream-traffic"), R.Agent("intersection-b", "--export", R.RESOURCE)]
    watch = IOFlowWatch()
    try:
        for ag in agents:
            ag.start()
        R.wait("flow configured (both ACKed)", R.configured, 60)
        time.sleep(3)
        scenario("S1 graceful Crossbar restart", lambda: R.sh("systemctl", "--user", "restart", "sdio-crossbar", timeout=200),
                 None, agents, watch, expect_degraded=False)
        time.sleep(5)
        scenario("S2 Crossbar killed (SIGKILL), systemd restarts it",
                 lambda: (R.sh("systemctl", "--user", "kill", "-s", "KILL", "sdio-crossbar"), time.sleep(1)),
                 None, agents, watch, expect_degraded=False)
        time.sleep(5)
        scenario("S3 Crossbar stopped 20 s (> longest lease)",
                 lambda: (R.sh("systemctl", "--user", "stop", "sdio-crossbar"), time.sleep(20)),
                 lambda: R.sh("systemctl", "--user", "start", "sdio-crossbar", timeout=200),
                 agents, watch, expect_degraded=True)
    finally:
        if not R.units_active():
            R.sh("systemctl", "--user", "start", "sdio-crossbar", "sdio-coordinator", "sdio-reconciler", check=False, timeout=200)
        for ag in agents:
            ag.stop()
        watch.stop()
        R.write_results(complete=True)
        R.log("summary: " + ", ".join(f"{r['test']}={r['result']}" for r in R.RESULTS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
