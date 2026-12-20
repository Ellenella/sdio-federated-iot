#!/usr/bin/env python3
"""Fault test 2, management outage: stop ONLY sdio-coordinator for N seconds, then start it
and record the management side of the recovery.

The coordinator unit is stopped with ``--job-mode=ignore-dependencies`` because
sdio-reconciler Requires= it (a plain stop would take the reconciler down too). Crossbar,
the reconciler, K3s and Stack4Things are not touched; the IOFlow is not changed.

Records (UTC, ms; WSL clock NTP-synced; CLOCK_MONOTONIC is system-wide, so the coordinator's
stored *_mono values convert with one (wall, monotonic) pair taken here):
- before the stop: per route of the current revision, the last renewal served, its lease and
  the stored upper bound of the grant's expiry;
- stop / start times, unit states, the coordinator's own "ready" log line;
- after the start: new sessions per domain, the NEW revision's route creation, first observed
  offers and install ACKs, IOFlow status changes, and coordinator/Crossbar error lines.

    env -u PYTHONPATH .venv/bin/python scripts/outage_evidence.py [--down 60] [--watch 60]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path.home() / ".local/state/sdio/coordinator.sqlite3"
LOGS = Path.home() / ".local/state/sdio/logs"
UNITS = ("sdio-crossbar", "sdio-coordinator", "sdio-reconciler")
T_WALL, T_MONO = time.time(), time.monotonic()


def m2u(mono: float | None) -> str | None:
    if mono is None:
        return None
    return datetime.fromtimestamp(T_WALL + (mono - T_MONO), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def now_u() -> str:
    return m2u(time.monotonic())


def sh(*args: str) -> str:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=60).stdout.strip()


def units() -> dict:
    return {u: sh("systemctl", "--user", "is-active", u) for u in UNITS}


def ioflow(flow: str, ns: str) -> dict:
    s = json.loads(sh("kubectl", "get", "ioflow", flow, "-n", ns, "-o", "jsonpath={.status}") or "{}")
    return {k: s.get(k) for k in ("phase", "routeRevision", "configured", "dataFresh", "reason")}


def db() -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    c.row_factory = sqlite3.Row
    return c


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow", default="b-sensor-to-a-remote-1")
    ap.add_argument("--namespace", default="sdio")
    ap.add_argument("--down", type=float, default=60.0)
    ap.add_argument("--watch", type=float, default=60.0)
    ap.add_argument("--run-id", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    a = ap.parse_args()
    out = ROOT / "docs/report/evidence/outage" / a.run_id
    out.mkdir(parents=True, exist_ok=False)
    lines: list[str] = []

    def log(msg: str, t: str | None = None) -> None:
        line = f"{t or now_u()} {msg}"
        lines.append(line)
        print(line, flush=True)

    uid = sh("kubectl", "get", "ioflow", a.flow, "-n", a.namespace, "-o", "jsonpath={.metadata.uid}")
    pre_status = ioflow(a.flow, a.namespace)
    log(f"pre: units {units()}; IOFlow {pre_status}")
    coord_log_offset = (LOGS / "coordinator.log").stat().st_size
    xbar_log_offset = (LOGS / "crossbar.log").stat().st_size

    # ---- stop
    t_stop_req = now_u()
    sh("systemctl", "--user", "stop", "--job-mode=ignore-dependencies", "sdio-coordinator")
    t_stopped = now_u()
    u_down = units()
    log(f"STOP requested (systemctl --user stop --job-mode=ignore-dependencies sdio-coordinator)", t_stop_req)
    log(f"stop returned; units {u_down}", t_stopped)

    c = db()
    prev_rev = c.execute("SELECT MAX(route_revision) FROM routes WHERE flow_uid=?", (uid,)).fetchone()[0]
    pre_routes = []
    for r in c.execute("SELECT * FROM routes WHERE flow_uid=? AND route_revision=?", (uid, prev_rev)):
        last = c.execute("SELECT lease_s, served_mono FROM offers WHERE flow_uid=? AND route_revision=? AND role=? "
                         "ORDER BY served_mono DESC LIMIT 1", (uid, prev_rev, r["role"])).fetchone()
        info = {"role": r["role"], "domain": r["domain_id"], "revision": prev_rev, "state": r["state"],
                "last_renewal_served_utc": m2u(r["last_offer_mono"]),
                "last_served_lease_s": last["lease_s"] if last else None,
                "upper_expiry_bound_utc": m2u(r["upper_expiry_mono"]),
                "confirmed_lower_deadline_utc": m2u(r["confirmed_lower_deadline_mono"])}
        pre_routes.append(info)
        log(f"route before stop: {json.dumps(info, sort_keys=True)}")
    sessions_before = {r["domain_id"]: r["session_id"] for r in
                       c.execute("SELECT domain_id, session_id FROM sessions WHERE active=1")}
    c.close()

    # ---- outage: watch the IOFlow status only (nothing is changed)
    last = None
    end = time.monotonic() + a.down
    while time.monotonic() < end:
        s = ioflow(a.flow, a.namespace)
        if s != last:
            log(f"IOFlow status (coordinator DOWN): {s}")
            last = s
        time.sleep(0.25)

    # ---- start
    t_start_req = now_u()
    sh("systemctl", "--user", "start", "sdio-coordinator")
    log(f"START requested (systemctl --user start sdio-coordinator); returned, units {units()}", t_start_req)
    ready = None
    for _ in range(600):
        with (LOGS / "coordinator.log").open() as fh:
            fh.seek(coord_log_offset)
            for ln in fh:
                if "coordinator ready" in ln and re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} ", ln):
                    ready = ln.strip()
        if ready:
            break
        time.sleep(0.05)
    t_ready = None
    if ready:
        lt = datetime.strptime(ready[:23], "%Y-%m-%d %H:%M:%S,%f").astimezone(timezone.utc)
        t_ready = lt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    log(f"coordinator READY (its own log line): {ready}", t_ready)

    # ---- recovery
    events: dict[str, str] = {}

    def ev(k: str, t: str | None, msg: str) -> None:
        if k not in events and t is not None:
            events[k] = t
            log(msg, t)

    end = time.monotonic() + a.watch
    while time.monotonic() < end:
        c = db()
        for r in c.execute("SELECT domain_id, session_id, opened_mono FROM sessions WHERE active=1"):
            if r["session_id"] != sessions_before.get(r["domain_id"]):
                ev(f"register:{r['domain_id']}", m2u(r["opened_mono"]),
                   f"{r['domain_id']} registered again (new session {r['session_id'][:8]})")
        for r in c.execute("SELECT * FROM routes WHERE flow_uid=? AND route_revision>?", (uid, prev_rev)):
            ev(f"created:{r['role']}", m2u(r["created_mono"]),
               f"{r['role']} route created for {r['domain_id']} (NEW revision {r['route_revision']})")
            if r["last_offer_mono"] is not None:
                o = c.execute("SELECT lease_s, MIN(served_mono) FROM offers WHERE flow_uid=? AND route_revision=? "
                              "AND role=?", (uid, r["route_revision"], r["role"])).fetchone()
                ev(f"offered:{r['role']}", m2u(o[1]),
                   f"{r['role']} offered (earliest serve kept, lease {o[0]} s)")
        for k in c.execute("SELECT role, domain_id, acked_mono FROM route_acks WHERE flow_uid=? AND route_revision>? "
                           "AND kind='install'", (uid, prev_rev)):
            ev(f"install_ack:{k['role']}", m2u(k["acked_mono"]), f"{k['role']} install ACK from {k['domain_id']}")
        old = {r["role"]: r["state"] for r in c.execute(
            "SELECT role, state FROM routes WHERE flow_uid=? AND route_revision=?", (uid, prev_rev))}
        if old and all(v in ("removed", "expired", "retired") for v in old.values()):
            ev("old_rev_terminal", now_u(), f"revision {prev_rev} routes terminal: {old}")
        c.close()
        s = ioflow(a.flow, a.namespace)
        if s != last:
            log(f"IOFlow status (after start): {s}")
            last = s
        if s.get("phase") == "Configured" and s.get("dataFresh") and s.get("routeRevision") != prev_rev:
            ev("configured_fresh", now_u(), "IOFlow Configured on the new revision with dataFresh=true")
        time.sleep(0.1)

    def errors(name: str, offset: int) -> list[str]:
        with (LOGS / name).open() as fh:
            fh.seek(offset)
            return [ln.rstrip()[:300] for ln in fh if re.search(r"ERROR|Traceback|fail-closed|WARNING", ln)]

    result = {"run_id": a.run_id, "flow": a.flow, "flow_uid": uid,
              "level": "integrated, LAN, real Windows A/B agents; management-side measurement only",
              "services_stopped": ["sdio-coordinator"], "services_not_touched": ["sdio-crossbar", "sdio-reconciler",
                                                                                   "k3s", "stack4things", "wsl"],
              "units_during_outage": u_down, "stop_requested_utc": t_stop_req, "stop_returned_utc": t_stopped,
              "start_requested_utc": t_start_req, "coordinator_ready_utc": t_ready,
              "revision_before": prev_rev, "routes_before_stop": pre_routes, "ioflow_before": pre_status,
              "recovery_events_utc": events, "ioflow_after": last,
              "coordinator_log_warnings_errors": errors("coordinator.log", coord_log_offset),
              "crossbar_log_warnings_errors": errors("crossbar.log", xbar_log_offset),
              "clock": "WSL wall clock, systemd-timesyncd NTP-synced; *_mono via one pair at script start"}
    (out / "results.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    (out / "timeline.log").write_text("\n".join(lines) + "\n")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
