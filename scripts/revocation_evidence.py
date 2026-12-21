#!/usr/bin/env python3
"""Revocation test (spec §9.3/§9.4): disable an IOFlow and measure the management side.

Records the exact UTC time of the ``kubectl patch`` that sets ``spec.enabled=false``, then
samples every 0.1 s (read-only): the IOFlow status, the coordinator's intent row, the route
rows of the current revision (state, last renewal served, terminal time) and the removal
ACKs. Monotonic times are converted to UTC with one (wall, monotonic) pair taken at patch
time on this host (WSL clock NTP-synced; record the offset of the agent hosts separately).

The edge-side numbers (last accepted sample, controller fallback) come from the agents'
own logs; this script gives the reference time and the coordinator-side events.

    env -u PYTHONPATH .venv/bin/python scripts/revocation_evidence.py [--flow NAME] [--duration 40]

Output: docs/report/evidence/revocation/<run-id>/ (results.json, timeline.log). Does NOT
re-enable the flow; that is a separate, explicit step.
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
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], check=True, capture_output=True, text=True, timeout=30).stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow", default="b-sensor-to-a-remote-1")
    ap.add_argument("--namespace", default="sdio")
    ap.add_argument("--duration", type=float, default=40.0)
    ap.add_argument("--run-id", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    a = ap.parse_args()
    out = ROOT / "docs/report/evidence/revocation" / a.run_id
    out.mkdir(parents=True, exist_ok=False)
    lines: list[str] = []

    obj = json.loads(kubectl("get", "ioflow", a.flow, "-n", a.namespace, "-o", "json"))
    uid, st = obj["metadata"]["uid"], obj.get("status", {})
    if not obj["spec"].get("enabled", True) or st.get("phase") != "Configured":
        sys.exit(f"flow must be enabled and Configured first (phase={st.get('phase')})")
    rev = int(st["routeRevision"])
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row

    def to_utc(mono: float | None) -> str | None:
        return None if mono is None else utc(T_WALL + (mono - T_MONO))

    def log(msg: str, mono: float | None = None) -> None:
        m = time.monotonic() if mono is None else mono
        line = f"{to_utc(m)} +{m - T_MONO:7.3f}s {msg}"
        lines.append(line)
        print(line, flush=True)

    # Reference time: just before the patch is submitted.
    T_WALL, T_MONO = time.time(), time.monotonic()
    kubectl("patch", "ioflow", a.flow, "-n", a.namespace, "--type=merge", "-p", '{"spec":{"enabled":false}}')
    t_patched = time.monotonic()
    log(f"kubectl patch spec.enabled=false submitted (returned after {t_patched - T_MONO:.3f}s); flow uid {uid}, revision {rev}",
        T_MONO)

    seen: dict[str, object] = {}
    events: dict[str, str | None] = {}

    def once(key: str, value: object, msg: str, mono: float | None = None) -> None:
        if seen.get(key) != value:
            seen[key] = value
            log(msg, mono)

    end = T_MONO + a.duration
    while time.monotonic() < end:
        intent = db.execute("SELECT enabled, generation, updated_mono FROM intent_snapshots WHERE flow_uid=?",
                            (uid,)).fetchone()
        if intent is not None and not intent["enabled"] and "coordinator_observed" not in events:
            events["coordinator_observed"] = to_utc(intent["updated_mono"])
            log("coordinator stored the disabled intent (revocation observed)", intent["updated_mono"])
        for r in db.execute("SELECT role, domain_id, state, last_offer_mono, terminal_mono, retire_reason FROM routes "
                            "WHERE flow_uid=? AND route_revision=?", (uid, rev)):
            role = r["role"]
            once(f"state:{role}", r["state"], f"{role} ({r['domain_id']}) route state -> {r['state']}"
                 + (f" ({r['retire_reason']})" if r["retire_reason"] else ""))
            if r["state"] != "active" and f"last_renewal:{role}" not in events:
                events[f"last_renewal:{role}"] = to_utc(r["last_offer_mono"])
                log(f"{role}: last renewal served before withdrawal", r["last_offer_mono"])
            if r["terminal_mono"] is not None and f"terminal:{role}" not in events:
                events[f"terminal:{role}"] = to_utc(r["terminal_mono"])
                log(f"{role}: route terminal ({r['state']})", r["terminal_mono"])
        for k in db.execute("SELECT role, domain_id, acked_mono FROM route_acks WHERE flow_uid=? AND route_revision=? "
                            "AND kind='removal'", (uid, rev)):
            if f"removal_ack:{k['role']}" not in events:
                events[f"removal_ack:{k['role']}"] = to_utc(k["acked_mono"])
                log(f"{k['role']}: removal ACK from {k['domain_id']}", k["acked_mono"])
        s = json.loads(kubectl("get", "ioflow", a.flow, "-n", a.namespace, "-o", "json")).get("status", {})
        once("ioflow", (s.get("phase"), s.get("cleanupComplete")),
             f"IOFlow status: phase={s.get('phase')} cleanupComplete={s.get('cleanupComplete')} reason={s.get('reason')!r}")
        if s.get("cleanupComplete") and "ioflow_cleanup_complete" not in events:
            events["ioflow_cleanup_complete"] = utc(time.time())
        time.sleep(0.1)

    rel = {k: None if v is None else round((datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() - T_WALL), 3)
           for k, v in events.items()}
    result = {"run_id": a.run_id, "level": "integrated, LAN, real Windows A/B agents (commit 1099d88); "
              "management-side measurement only", "flow": a.flow, "flow_uid": uid, "revision": rev,
              "t0_patch_submitted_utc": utc(T_WALL), "patch_returned_after_s": round(t_patched - T_MONO, 3),
              "events_utc": events, "seconds_after_t0": rel,
              "clock": "WSL wall clock, systemd-timesyncd NTP-synced; monotonic converted with one pair at t0"}
    (out / "results.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    (out / "timeline.log").write_text("\n".join(lines) + "\n")
    print(json.dumps(result, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
