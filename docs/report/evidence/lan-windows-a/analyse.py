"""Recompute the Windows A figures used in report.md. Standard library only.

    python3 analyse.py 20261220-demo-a-001
"""
import collections
import gzip
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

run = Path(sys.argv[1])


def rows(name):
    with gzip.open(run / f"{name}.gz", "rt", encoding="utf-8", errors="replace") as handle:
        return [json.loads(line) for line in handle if line.lstrip().startswith("{")]


def at(row):
    return datetime.fromisoformat(row["ts_utc"].replace("Z", "+00:00"))


agent = rows("agent-a-live.out")
print("agent A events:", dict(collections.Counter(r["event"] for r in agent)))

control = rows("demo-a-001-traffic_controller.jsonl")
print("controller run:", control[0]["ts_utc"], "to", control[-1]["ts_utc"])
remote = [r for r in control if r["event"] == "local_input" and r["resource_id"] == "sensor-b"]
print("remote inputs used:", len(remote), dict(collections.Counter(r["revision"] for r in remote)))
modes = [r for r in control if r["event"] == "controller_mode"]
for row, nxt in zip(modes, modes[1:] + [control[-1]]):
    print(" ", row["ts_utc"][11:23], row["mode"], f"{(at(nxt) - at(row)).total_seconds():.1f} s")
for row in control:
    if row["event"] == "route_removed":
        print("  route removed", row["ts_utc"][11:23], "revision", row["revision"], row["reason"])
green = collections.defaultdict(list)
for row in control:
    if row["event"] == "light_command":
        green[row["mode"]].append(row["next_green_seconds"])
for mode, values in green.items():
    print("green", mode, "n", len(values), "min", min(values), "max", max(values), "mean", round(statistics.mean(values), 1))

samples = [at(r) for r in rows("demo-a-001-sensor.jsonl") if r["event"] == "sensor_sample"]
print("sensor A samples:", len(samples), "largest gap",
      max((b - a).total_seconds() for a, b in zip(samples, samples[1:])), "s")
light = [r for r in rows("demo-a-001-light.jsonl") if r["event"] == "light_transition"]
print("light transitions:", dict(collections.Counter((r.get("from_phase"), r.get("to_phase")) for r in light)))
for start, end in (("19:11:34", "19:12:49"), ("19:23:32", "19:24:47")):
    print("  transitions in outage", start, end, sum(start <= r["ts_utc"][11:19] <= end for r in light))

with gzip.open(run / "broker-a.log.gz", "rt", encoding="utf-8", errors="replace") as handle:
    lines = handle.read().splitlines()
print("broker A: PUBLISH received from peer-b:", sum("Received PUBLISH from peer-b " in l for l in lines),
      "| peer writes denied:", sum("Denied PUBLISH from smoke-peer-b" in l for l in lines),
      "| local writes denied:", sum("Denied PUBLISH from smoke-" in l and "peer-b" not in l for l in lines))
