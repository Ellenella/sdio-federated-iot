#!/usr/bin/env python3
"""Read-only recorder for the fault tests: every 0.2 s, record changes of the IOFlow status
(phase, routeRevision, configured, dataFresh, reason), the coordinator's route rows (revision,
role, state) and the time since each domain's last valid poll (flagged when > 3 s). One JSON
line per change, UTC wall time (WSL clock, NTP-synced). Writes nothing anywhere else.

    env -u PYTHONPATH .venv/bin/python scripts/flow_status_recorder.py --hours 2
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path.home() / ".local/state/sdio/coordinator.sqlite3"


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow", default="b-sensor-to-a-remote-1")
    ap.add_argument("--namespace", default="sdio")
    ap.add_argument("--hours", type=float, default=2.0)
    a = ap.parse_args()
    out = ROOT / "docs/report/evidence/fault-watch" / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".jsonl")
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)
    last: dict[str, object] = {}
    end = time.monotonic() + a.hours * 3600
    with out.open("a") as fh:
        while time.monotonic() < end:
            try:
                s = json.loads(subprocess.run(["kubectl", "get", "ioflow", a.flow, "-n", a.namespace, "-o",
                                               "jsonpath={.status}"], capture_output=True, text=True,
                                              timeout=10).stdout or "{}")
                cur = {"ioflow": {k: s.get(k) for k in ("phase", "routeRevision", "configured", "dataFresh", "reason")},
                       "routes": [list(r) for r in db.execute(
                           "SELECT route_revision, role, state FROM routes WHERE state NOT IN ('removed','expired') "
                           "ORDER BY route_revision, role")]}
                m = time.monotonic()
                gaps = {d: round(m - t, 1) for d, t in db.execute(
                    "SELECT domain_id, last_seen_mono FROM sessions WHERE active=1")}
                cur["poll_gap_over_3s"] = sorted(d for d, g in gaps.items() if g > 3)
            except Exception as exc:  # noqa: BLE001
                cur = {"error": repr(exc)}
            for k, v in cur.items():
                if last.get(k) != v:
                    fh.write(json.dumps({"t": now_utc(), k: v}, sort_keys=True) + "\n")
                    fh.flush()
                    last[k] = v
            time.sleep(0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
