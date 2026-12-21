#!/usr/bin/env python3
"""R10 mapping run (integrated, local host; Ubuntu reference agents, NOT Windows agents, no MQTT data).

Covers what r10_evidence.py does not: the operator mapping is REMOVED from a live flow,
incorrect mappings are refused, the correct mapping restores the flow on a new revision,
and deleting the IOFlow leaves the Crossplane Device and the IoTronic board intact.

    env -u PYTHONPATH .venv/bin/python <this file> --run-id ID

Reuses the helpers of scripts/r10_evidence.py (same agents, same operator CLI, same records).
Restores the mapping and re-applies kubernetes/examples-ioflow-b-to-a.yaml at the end.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path("/home/ellen/DS/sdio-federated-iot")
sys.path.insert(0, str(ROOT / "scripts"))
import r10_evidence as R  # noqa: E402

FLOW = "b-sensor-to-a-remote-1"
MANIFEST = str(ROOT / "kubernetes/examples-ioflow-b-to-a.yaml")


def holds(ag: R.Agent) -> dict:
    return {"source": ag.active("source"), "destination": ag.active("destination")}


def board_iotronic(board: str) -> str:
    out = R.sh(str(ROOT / "scripts/s4t_api.sh"), f"boards/{board}", "sdio-reader", check=False)
    try:
        return json.loads(out).get("status", "?")
    except ValueError:
        return out.strip()[-80:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    a = ap.parse_args()
    R.RUN_ID = a.run_id
    R.LEVEL = "integrated, local host; reference agents on loopback, not Windows agents; no MQTT data"
    R.OUT = ROOT / "docs/report/evidence/r10-mapping" / a.run_id
    R.OUT.mkdir(parents=True, exist_ok=False)
    R.log(f"R10 mapping run {a.run_id} ({R.LEVEL})")
    dev = R.device_conditions()
    board = dev["board_uuid"]
    ok, lst = R.op("list")
    R.log(f"preconditions device={json.dumps(dev)} mappings={json.dumps(lst)}")
    A = R.Agent("intersection-a", "--local", "upstream-traffic")
    B = R.Agent("intersection-b", "--export", R.RESOURCE)
    restored = False
    try:
        A.start(); B.start()
        _, rev0 = R.wait("flow configured (both ACKed)", R.configured, 60)

        # M1: remove the mapping from a live flow
        R.log("M1 remove mapping from the live flow")
        t0 = time.monotonic()
        r_rm = R.op("remove", R.DOMAIN, R.RESOURCE)
        t_rm = time.monotonic()
        # Timing sources: the agents' own grant state and the IOFlow status. (Operator `status`
        # is refused for an unmapped resource by design, so it cannot be used here.)
        el_b, _ = R.wait("B holds no source grant", lambda: B.active("source") is None or None, 20, every=0.05)
        el_a, _ = R.wait("A holds no destination grant", lambda: A.active("destination") is None or None, 20, every=0.05)
        _, reason = R.wait("IOFlow reason names the missing mapping", lambda: (lambda r: r if "boardMapping" in r else None)(
            R.sh("kubectl", "get", "ioflow", FLOW, "-n", "sdio", "-o", "jsonpath={.status.phase}: {.status.reason}")), 20)
        el_io = time.monotonic() - t_rm
        r_st = R.op("status", R.DOMAIN, R.RESOURCE)
        R.record("mapping removed from live flow", "integration (live coordinator + reference agents)",
                 "grants withdrawn, IOFlow not Configured, reason names the missing mapping",
                 {"remove accepted": r_rm[0], "B source withdrawn": B.active("source") is None,
                  "A destination withdrawn": A.active("destination") is None,
                  "IOFlow reason names missing boardMapping": bool(reason) and not str(reason).startswith("Configured"),
                  "operator status refused for unmapped resource": not r_st[0]},
                 {"revision_before": rev0, "ioflow": reason, "operator_status": r_st[1],
                  "seconds_remove_to_B_source_gone": round(el_b, 2),
                  "seconds_remove_to_A_destination_gone": round(el_a + el_b, 2),
                  "seconds_remove_to_ioflow_reason": round(el_io, 2)})

        # M2: incorrect mappings are refused and grant nothing
        R.log("M2 incorrect mappings")
        r_zero = R.op("set", R.DOMAIN, R.RESOURCE, R.DEVICE, "--board-id", "00000000-0000-0000-0000-000000000000")
        r_dev = R.op("set", R.DOMAIN, R.RESOURCE, "does-not-exist")
        time.sleep(8)  # > several polls and observer cycles
        s = R.status()
        _, lst2 = R.op("list")
        R.record("incorrect mapping refused", "integration (live coordinator + reference agents)",
                 "refused; no mapping stored; no grant",
                 {"wrong board id refused": (not r_zero[0]) and "does not match" in str(r_zero[1]),
                  "non-allowlisted device refused": (not r_dev[0]) and "allowlist" in str(r_dev[1]),
                  "no mapping stored": not lst2.get("mappings"),
                  "flow still not configured": not R.configured(s),
                  "no grants held": holds(A)["destination"] is None and holds(B)["source"] is None},
                 {"wrong_board_id": r_zero[1], "non_allowlisted": r_dev[1], "reason": R.flow(s).get("reason")})

        # M3: correct mapping restores the flow on a new revision
        R.log("M3 correct mapping")
        r_set = R.op("set", R.DOMAIN, R.RESOURCE, R.DEVICE)
        restored = r_set[0]
        el_e, _ = R.wait("eligible", lambda: R.status().get("eligible") or None, 20)
        el_c, rev1 = R.wait("flow configured again", R.configured, 40)
        R.record("correct mapping restores flow", "integration (live coordinator + reference agents)",
                 "eligible, configured on a new revision, identity unchanged",
                 {"set accepted": r_set[0], "new revision": bool(rev1) and rev1 > (rev0 or 0),
                  "same managed uid": R.status().get("mapping", {}).get("managed_uid") == dev["uid"],
                  "same board id": R.status().get("mapping", {}).get("external_board_id") == board,
                  "A holds destination": A.active("destination") == rev1,
                  "B holds source": B.active("source") == rev1},
                 {"set": r_set[1], "revision_before": rev0, "revision_after": rev1,
                  "seconds_to_eligible": round(el_e, 2), "seconds_eligible_to_configured": round(el_c, 2)})

        # M4: delete the IOFlow; the board must survive
        R.log("M4 delete IOFlow, check board survival, re-apply")
        t0 = time.monotonic()
        R.sh("kubectl", "delete", "-f", MANIFEST, "--wait=true", timeout=120)
        el_del = time.monotonic() - t0
        dev_after = R.device_conditions()
        board_status = board_iotronic(board)
        boards = json.loads(R.sh(str(ROOT / "scripts/s4t_api.sh"), "boards"))["boards"]
        R.record("IOFlow deletion preserves board", "integration (K3s + Crossplane + IoTronic)",
                 "IOFlow gone after cleanup; Device and board unchanged",
                 {"grants withdrawn": A.active("destination") is None and B.active("source") is None,
                  "Device still Ready": dev_after["Ready"] == "True",
                  "same Device UID": dev_after["uid"] == dev["uid"],
                  "same board UUID": dev_after["board_uuid"] == board,
                  "IoTronic board online": board_status == "online",
                  "exactly one board": len(boards) == 1},
                 {"seconds_delete_to_gone": round(el_del, 2), "device_after": dev_after,
                  "iotronic_status": board_status, "boards": [b["uuid"] for b in boards]})
        R.sh("kubectl", "apply", "-f", MANIFEST)
        el_r, rev2 = R.wait("re-applied IOFlow configured", R.configured, 60)
        R.log(f"re-applied IOFlow configured rev={rev2} after {round(el_r, 1)}s; ioflow={R.ioflow_phase()}")
    finally:
        if not restored:
            R.op("set", R.DOMAIN, R.RESOURCE, R.DEVICE)
        if not R.sh("kubectl", "get", "ioflow", FLOW, "-n", "sdio", "-o", "name", check=False).strip():
            R.sh("kubectl", "apply", "-f", MANIFEST, check=False)
        for ag in (A, B):
            ag.stop()
        R.write_results(complete=True)
        R.log("summary: " + ", ".join(f"{r['test']}={r['result']}" for r in R.RESULTS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
