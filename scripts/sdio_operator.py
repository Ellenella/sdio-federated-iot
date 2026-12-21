#!/usr/bin/env python3
"""SDIO operator CLI: board mappings over the LOCAL Unix service socket only.

    sdio_operator.py set <domain> <resource> <device> [--board-id UUID]
    sdio_operator.py remove <domain> <resource>
    sdio_operator.py list
    sdio_operator.py status <domain> <resource>
    sdio_operator.py --as sdio-reconciler list     # negative test: must be denied

The mapped identity (Device UID + IoTronic board UUID) is resolved by the coordinator
from the allowlisted Crossplane Device; ``--board-id`` is only an expectation that must
match. The ticket is read from ~/.config/sdio/secrets/<authid>.ticket (0600), never argv.
Run with the project venv and PYTHONPATH cleared (ROS trap), e.g.
    env -u PYTHONPATH .venv/bin/python scripts/sdio_operator.py list
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

from federation.contracts import (  # noqa: E402
    PROC_OP_BOARD_STATUS,
    PROC_OP_LIST_BOARD_MAPPINGS,
    PROC_OP_REMOVE_BOARD_MAPPING,
    PROC_OP_SET_BOARD_MAPPING,
)

SECRETS = Path.home() / ".config/sdio/secrets"


def default_socket() -> str:
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return f"unix:{run}/sdio/crossbar.sock"


def read_ticket(authid: str) -> str:
    p = SECRETS / f"{authid}.ticket"
    if p.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        sys.exit(f"{p} must be 0600")
    return p.read_text().strip()


async def call(url: str, authid: str, proc: str, payload: dict) -> tuple[bool, object]:
    from sdio_ref_agent import connect  # noqa: E402  (autobahn client helper)

    session, _ = await connect(url, None, authid, read_ticket(authid))
    try:
        return True, await session.call(proc, payload)
    except Exception as exc:  # noqa: BLE001 - report WAMP error URI
        return False, {"error": getattr(exc, "error", type(exc).__name__),
                       "message": (getattr(exc, "args", None) or [""])[0]}
    finally:
        session.leave()
        await asyncio.sleep(0.1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=default_socket(), help="unix:/path (default: service socket)")
    ap.add_argument("--as", dest="authid", default="sdio-operator", help="authid (negative tests only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set"); s.add_argument("domain"); s.add_argument("resource"); s.add_argument("device")
    s.add_argument("--board-id")
    r = sub.add_parser("remove"); r.add_argument("domain"); r.add_argument("resource")
    sub.add_parser("list")
    st = sub.add_parser("status"); st.add_argument("domain"); st.add_argument("resource")
    a = ap.parse_args(argv)
    if not a.url.startswith("unix:"):
        sys.exit("operator calls are only allowed over the local Unix service socket")
    if a.cmd == "set":
        proc, payload = PROC_OP_SET_BOARD_MAPPING, {"domain_id": a.domain, "resource_id": a.resource,
                                                   "device": a.device}
        if a.board_id:
            payload["board_id"] = a.board_id
    elif a.cmd == "remove":
        proc, payload = PROC_OP_REMOVE_BOARD_MAPPING, {"domain_id": a.domain, "resource_id": a.resource}
    elif a.cmd == "list":
        proc, payload = PROC_OP_LIST_BOARD_MAPPINGS, {}
    else:
        proc, payload = PROC_OP_BOARD_STATUS, {"domain_id": a.domain, "resource_id": a.resource}
    ok, out = asyncio.run(call(a.url, a.authid, proc, payload))
    print(json.dumps(out, indent=1, sort_keys=True, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
