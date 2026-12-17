"""Coordinator entry point (joins Crossbar over the Unix service socket).

    python -m federation.super_broker.main --config /etc/sdio/management.toml [--init]

- ``--init`` is the ONLY way to create a new database; otherwise a missing
  database fails closed (no silent empty state).
- The WAMP ticket is read from the env var named in [wamp].ticket_env or the
  file in [wamp].ticket_file (0600); it is never logged or put in config.
- Integrated profile requires a wired, approved BoardEvidenceSource; there is
  none yet, so integrated startup fails closed (no silent isolated fallback).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _load_toml(path: Path) -> dict:
    try:
        import tomllib  # Python >= 3.11
    except ModuleNotFoundError:  # pragma: no cover
        sys.exit("Python >= 3.11 required for TOML config (tomllib)")
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _secret(cfg: dict) -> str:
    env = cfg.get("ticket_env")
    if env and os.environ.get(env):
        return os.environ[env]
    f = cfg.get("ticket_file")
    if f:
        p = Path(f)
        if p.stat().st_mode & 0o077:
            sys.exit(f"{p} must not be group/world readable")
        return p.read_text().strip()
    sys.exit("no WAMP ticket configured (ticket_env or ticket_file)")


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - runtime only
    from federation.board_verifier import BoardVerifier
    from federation.contracts import RunProfile
    from federation.coordinator import Coordinator
    from federation.errors import FailClosedError
    from federation.snapshots import SnapshotService
    from federation.sqlite_store import SqliteStore
    from federation.wamp_service import run

    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--init", action="store_true", help="create a NEW empty database")
    args = ap.parse_args(argv)
    import logging
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = _load_toml(args.config)

    profile = RunProfile(cfg["profile"]["run_profile"])
    if profile is RunProfile.INTEGRATED:
        raise FailClosedError("integrated profile has no approved BoardEvidenceSource yet")
    store = SqliteStore(Path(cfg["sqlite"]["path"]), create_if_missing=args.init)
    store.open()
    boards = BoardVerifier(profile=profile)
    coord = Coordinator.create(store, profile=profile, boards=boards)
    coord.start()
    wamp = cfg["wamp"]
    snaps = SnapshotService(store=store, policy=coord.policy, boards=boards, reader=None)  # type: ignore[arg-type]
    from federation.wamp_service import build_transport
    transport = build_transport(wamp["coordinator_transport"], ca_file=wamp.get("ca_file"))
    run(coord, snaps, transport=transport, realm=wamp["realm"], authid=wamp["authid"],
        ticket=_secret(wamp), tick_interval_s=float(cfg.get("coordinator", {}).get("tick_interval_s", 1.0)))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
