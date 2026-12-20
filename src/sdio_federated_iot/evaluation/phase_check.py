"""Check light_transition records for E1 "no invalid phase transitions".

Reads JSON-lines logs (spec §14.3), keeps ``component == "light"`` /
``event == "light_transition"`` records of one domain and run, and checks:

* order is GREEN -> YELLOW -> RED -> GREEN only (first record is the start);
* YELLOW and RED last their configured seconds, GREEN lasts
  ``green_seconds`` of that phase and stays within [min, max];
* durations are measured with the light host's ``monotonic_ms`` (never
  across hosts), within ``tolerance_ms`` (loop tick + scheduling jitter).

    python -m sdio_federated_iot.evaluation.phase_check LOG.jsonl \
        --config configs/domain-a.yaml [--run-id e1-001] [--tolerance-ms 250]
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ..common.config import load_domain_config

NEXT = {"GREEN": "YELLOW", "YELLOW": "RED", "RED": "GREEN"}


@dataclass(slots=True)
class PhaseReport:
    transitions: int = 0
    green_durations_s: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.transitions > 0 and not self.errors


def check_transitions(
    records: Iterable[dict],
    *,
    domain: str,
    min_green: int,
    max_green: int,
    yellow: int,
    red: int,
    run_id: str | None = None,
    tolerance_ms: int = 250,
) -> PhaseReport:
    report = PhaseReport()
    previous: dict | None = None
    for rec in records:
        if rec.get("component") != "light" or rec.get("event") != "light_transition":
            continue
        if rec.get("domain") != domain or (run_id is not None and rec.get("run_id") != run_id):
            continue
        phase = rec.get("to_phase")
        if phase not in NEXT:
            report.errors.append(f"unknown phase {phase!r}")
            continue
        if previous is not None:
            report.transitions += 1
            prev_phase = previous["to_phase"]
            if NEXT[prev_phase] != phase:
                report.errors.append(f"illegal {prev_phase}->{phase} at {rec.get('monotonic_ms')}")
            if rec.get("from_phase") not in (None, prev_phase):
                report.errors.append(f"from_phase mismatch at {rec.get('monotonic_ms')}")
            elapsed_ms = rec["monotonic_ms"] - previous["monotonic_ms"]
            if prev_phase == "GREEN":
                expected = previous["green_seconds"]
                report.green_durations_s.append(elapsed_ms / 1000)
                if not min_green <= expected <= max_green:
                    report.errors.append(f"green_seconds {expected} outside [{min_green},{max_green}]")
            else:
                expected = yellow if prev_phase == "YELLOW" else red
            if abs(elapsed_ms - expected * 1000) > tolerance_ms:
                report.errors.append(
                    f"{prev_phase} lasted {elapsed_ms} ms, expected {expected * 1000} ms "
                    f"(±{tolerance_ms}) at {rec.get('monotonic_ms')}"
                )
        previous = rec
    if report.transitions == 0:
        report.errors.append("no light transitions found")
    return report


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check E1 light phase transitions")
    parser.add_argument("log", type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--tolerance-ms", type=int, default=250)
    args = parser.parse_args(argv)
    config = load_domain_config(args.config)
    c = config.controller
    report = check_transitions(
        read_jsonl(args.log),
        domain=config.domain_id,
        min_green=c.min_green_seconds,
        max_green=c.max_green_seconds,
        yellow=c.yellow_seconds,
        red=c.red_seconds,
        run_id=args.run_id,
        tolerance_ms=args.tolerance_ms,
    )
    greens = sorted(set(round(g) for g in report.green_durations_s))
    print(json.dumps({"ok": report.ok, "transitions": report.transitions,
                      "green_seconds_seen": greens, "errors": report.errors[:20]}))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
