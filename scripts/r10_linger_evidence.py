#!/usr/bin/env python3
"""R10 post-boot check: "Ubuntu/WSL restart (linger)".

Run AFTER `wsl --shutdown` + restart, without starting anything by hand first. It is
read-only towards the stack (no restarts, no scaling, no K8s writes). It reads boot and unit
timestamps, the coordinator's fail-closed exits since its last pre-boot line, K3s pod readiness
and the Device conditions, then connects the two Ubuntu reference agents on loopback (as
r10_evidence.py does) and measures how long until the flow is configured and the IOFlow follows.

Evidence level: integrated, single host, reference agents. Not LAN, Windows or E1-E4 evidence.
Output: docs/report/evidence/r10/<run-id>-linger/ (results.json, timeline.log, agent logs).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import r10_evidence as h  # noqa: E402  (shared helpers: sh, op, status, wait, Agent, ...)

UNITS = ("sdio-crossbar", "sdio-coordinator", "sdio-reconciler")
COORD_LOG = Path.home() / ".local/state/sdio/logs/coordinator.log"


def ts(s: str) -> float:
    """systemd 'Sun 2026-12-20 17:10:38 CET' -> epoch seconds."""
    m = re.search(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", s)
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp() if m else 0.0


def unit_info(unit: str, user: bool = True) -> dict:
    argv = ["systemctl", *(["--user"] if user else []), "show", unit,
            "-p", "ActiveState,NRestarts,ActiveEnterTimestamp,ExecMainStartTimestamp"]
    return dict(line.split("=", 1) for line in h.sh(*argv).splitlines() if "=" in line)


def coordinator_fail_closed_since_boot() -> dict:
    """Count FailClosedError tracebacks after the last timestamped pre-boot line (tracebacks
    from start-up failures carry no timestamp of their own)."""
    lines = COORD_LOG.read_text(errors="replace").splitlines()
    boot = datetime.fromtimestamp(BOOT).strftime("%Y-%m-%d %H:%M:%S")
    stamp = re.compile(r"^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)")
    start = 0
    first_after = None
    for i, ln in enumerate(lines):
        m = stamp.match(ln)
        if m:
            t = f"{m.group(1)} {m.group(2)}"
            if t < boot:
                start = i + 1
            elif first_after is None:
                first_after = i
    seg = lines[start:first_after if first_after is not None else len(lines)]
    errs = [ln for ln in seg if ln.startswith("federation.errors.FailClosedError")]
    ready = [ln[:19] for ln in lines[start:] if "coordinator ready" in ln]
    return {"fail_closed_exits": len(errs), "reason": sorted(set(errs)),
            "first_ready_after_boot": ready[0] if ready else None}


def pods_ready() -> dict:
    pods = json.loads(h.sh("kubectl", "get", "pods", "-A", "-o", "json"))["items"]
    bad = [f'{p["metadata"]["namespace"]}/{p["metadata"]["name"]}' for p in pods
           if p["status"].get("phase") != "Succeeded"
           and not all(c.get("ready") for c in p["status"].get("containerStatuses", []))]
    return {"pods": len(pods), "not_ready": bad}


BOOT = 0.0


def main() -> int:
    global BOOT
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-linger")
    a = ap.parse_args()
    h.RUN_ID = a.run_id
    h.OUT = h.ROOT / "docs/report/evidence/r10" / a.run_id
    h.OUT.mkdir(parents=True, exist_ok=False)
    h.log(f"R10 linger check {a.run_id} ({h.LEVEL})")

    BOOT = datetime.strptime(h.sh("uptime", "-s").strip(), "%Y-%m-%d %H:%M:%S").timestamp()
    linger = h.sh("loginctl", "show-user", "--property=Linger", "--value", h.sh("id", "-un").strip()).strip()
    sessions = h.sh("loginctl", "list-sessions", "--no-legend", check=False).strip()
    units = {u: unit_info(u) for u in UNITS}
    k3s = unit_info("k3s", user=False)
    since = {u: round(ts(i.get("ActiveEnterTimestamp", "")) - BOOT, 1) for u, i in units.items()}
    since["k3s"] = round(ts(k3s.get("ActiveEnterTimestamp", "")) - BOOT, 1)
    coord = coordinator_fail_closed_since_boot()
    pods = pods_ready()
    dev = h.device_conditions()
    pre = {"boot": datetime.fromtimestamp(BOOT).isoformat(), "linger": linger, "login_sessions": sessions,
           "units": units, "k3s": k3s, "seconds_boot_to_active": since, "coordinator": coord,
           "pods": pods, "device": dev}
    h.log(f"post-boot state {json.dumps(pre, default=str)}")

    s0 = h.status()
    agents = [h.Agent("intersection-a", "--local", "remote-input-1", "remote-input-2"),
              h.Agent("intersection-b", "--export", h.RESOURCE)]
    try:
        t = time.monotonic()
        for ag in agents:
            ag.start()
        el_cfg, rev = h.wait("flow configured after agents connect", h.configured, 120)
        el_io, _ = h.wait("IOFlow Configured", lambda: h.ioflow_phase() == f"Configured/{rev}", 60)
        s1 = h.status()
        checks = {
            "linger enabled": linger == "yes",
            "units active without a login": all(i.get("ActiveState") == "active" for i in units.values()),
            "k3s active": k3s.get("ActiveState") == "active",
            "all pods ready": not pods["not_ready"],
            "coordinator ready after boot": bool(coord["first_ready_after_boot"]),
            "fail-closed while evidence source down (no start on stale/absent evidence)":
                all("board evidence source not usable" in r for r in coord["reason"]),
            "Device Ready+Synced": dev["Ready"] == "True" and dev["Synced"] == "True",
            "board eligible before agents": bool(s0.get("eligible")),
            "flow configured": bool(rev),
            "IOFlow Configured": el_io >= 0,
        }
        h.record("Ubuntu/WSL restart (linger)", "integration (real wsl --shutdown, run by the user)",
                 "units start at boot without login; flow recovers once agents connect", checks,
                 {"seconds_boot_to_active": since, "coordinator": coord,
                  "seconds_agents_to_configured": el_cfg, "seconds_to_ioflow_configured": el_io,
                  "revision": rev, "eligibility_before": s0.get("eligibility_reason"),
                  "eligibility_after": s1.get("eligibility_reason"), "ioflow": h.ioflow_phase(),
                  "seconds_total": round(time.monotonic() - t, 1)})
    finally:
        for ag in agents:
            ag.stop()
        h.write_results(complete=True)
        h.log("summary: " + ", ".join(f"{r['test']}={r['result']}" for r in h.RESULTS))
    return 0 if all(r["result"] == "pass" for r in h.RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
