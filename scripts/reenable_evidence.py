#!/usr/bin/env python3
"""Re-enable test (follows scripts/revocation_evidence.py): set ``spec.enabled=true`` on a
disabled IOFlow and record the management side of the NEW revision: route creation,
first offers, install ACKs (destination before source), Configured and dataFresh.

Same method as the revocation script: exact UTC time of the patch, read-only sampling of
the coordinator DB and the IOFlow status every 0.1 s, monotonic -> UTC with one pair at t0.

    env -u PYTHONPATH .venv/bin/python scripts/reenable_evidence.py [--flow NAME] [--duration 30]

Output: docs/report/evidence/reenable/<run-id>/ (results.json, timeline.log).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path.home() / ".local/state/sdio/coordinator.sqlite3"


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], check=True, capture_output=True, text=True, timeout=30).stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow", default="b-sensor-to-a-remote-1")
    ap.add_argument("--namespace", default="sdio")
    ap.add_argument("--duration", type=float, default=30.0)
    ap.add_argument("--run-id", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    a = ap.parse_args()

    obj = json.loads(kubectl("get", "ioflow", a.flow, "-n", a.namespace, "-o", "json"))
    uid = obj["metadata"]["uid"]
    if obj["spec"].get("enabled", True):
        sys.exit("flow is already enabled; run the revocation test first")
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    prev_rev = db.execute("SELECT COALESCE(MAX(route_revision), 0) FROM routes WHERE flow_uid=?", (uid,)).fetchone()[0]
    out = ROOT / "docs/report/evidence/reenable" / a.run_id
    out.mkdir(parents=True, exist_ok=False)
    lines: list[str] = []
    events: dict[str, float] = {}   # name -> monotonic

    T_WALL, T_MONO = time.time(), time.monotonic()
    to_utc = lambda m: utc(T_WALL + (m - T_MONO))  # noqa: E731

    def log(msg: str, mono: float) -> None:
        line = f"{to_utc(mono)} +{mono - T_MONO:7.3f}s {msg}"
        lines.append(line)
        print(line, flush=True)

    def event(name: str, mono: float, msg: str) -> None:
        if name not in events:
            events[name] = mono
            log(msg, mono)

    kubectl("patch", "ioflow", a.flow, "-n", a.namespace, "--type=merge", "-p", '{"spec":{"enabled":true}}')
    log(f"kubectl patch spec.enabled=true submitted (returned after {time.monotonic() - T_MONO:.3f}s); "
        f"flow uid {uid}, previous revision {prev_rev}", T_MONO)

    rev = None
    last_status = None
    end = T_MONO + a.duration
    while time.monotonic() < end:
        intent = db.execute("SELECT enabled, updated_mono FROM intent_snapshots WHERE flow_uid=?", (uid,)).fetchone()
        if intent is not None and intent["enabled"]:
            event("coordinator_observed", intent["updated_mono"], "coordinator stored the enabled intent")
        for r in db.execute("SELECT route_revision, role, domain_id, created_mono, last_offer_mono, lease_seconds "
                            "FROM routes WHERE flow_uid=? AND route_revision>? ORDER BY created_mono", (uid, prev_rev)):
            rev = rev or r["route_revision"]
            event(f"route_created:{r['role']}", r["created_mono"],
                  f"{r['role']} route created for {r['domain_id']} (NEW revision {r['route_revision']})")
            if r["last_offer_mono"] is not None:
                event(f"offered:{r['role']}", r["last_offer_mono"],
                      f"{r['role']} offered in a poll (route max lease {r['lease_seconds']} s) [first observed serve]")
        for k in db.execute("SELECT role, domain_id, acked_mono FROM route_acks WHERE flow_uid=? AND route_revision>? "
                            "AND kind='install'", (uid, prev_rev)):
            event(f"install_ack:{k['role']}", k["acked_mono"], f"{k['role']} install ACK from {k['domain_id']}")
        s = json.loads(kubectl("get", "ioflow", a.flow, "-n", a.namespace, "-o", "json")).get("status", {})
        cur = (s.get("phase"), s.get("routeRevision"), s.get("dataFresh"))
        now = time.monotonic()
        if cur != last_status:
            last_status = cur
            log(f"IOFlow status: phase={cur[0]} routeRevision={cur[1]} dataFresh={cur[2]} reason={s.get('reason')!r}", now)
        if cur[0] == "Configured":
            event("ioflow_configured", now, "IOFlow Configured observed")
        if cur[2]:
            event("ioflow_data_fresh", now, "IOFlow dataFresh=true observed")
            if "ioflow_configured" in events and now - events["ioflow_data_fresh"] > 3:
                break
        time.sleep(0.1)

    result = {"run_id": a.run_id, "flow": a.flow, "flow_uid": uid, "previous_revision": prev_rev, "new_revision": rev,
              "level": "integrated, LAN, real Windows A/B agents (commit 1099d88); management-side measurement only",
              "t0_patch_submitted_utc": utc(T_WALL),
              "events_utc": {k: to_utc(v) for k, v in events.items()},
              "seconds_after_t0": {k: round(v - T_MONO, 3) for k, v in events.items()},
              "note": "offered:* is the latest serve seen at the first 0.1 s sample after the route existed "
                      "(the DB keeps only the last serve), so it is an upper bound on the first offer",
              "clock": "WSL wall clock, systemd-timesyncd NTP-synced; monotonic converted with one pair at t0"}
    (out / "results.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    (out / "timeline.log").write_text("\n".join(lines) + "\n")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
