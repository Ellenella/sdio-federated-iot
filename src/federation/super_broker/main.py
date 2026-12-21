"""Coordinator entry point (joins Crossbar over the Unix service socket).

    python -m federation.super_broker.main --config /etc/sdio/management.toml [--init]

- ``--init`` is the ONLY way to create a new database; otherwise a missing
  database fails closed (no silent empty state).
- The WAMP ticket is read from the env var named in [wamp].ticket_env or the
  file in [wamp].ticket_file (0600); it is never logged or put in config.
- Integrated profile wires the Stack4Things evidence source from [board]
  (Keystone/IoTronic ClusterIP URLs, the read-only sdio-reader identity whose
  password is read from a 0600 file, the Device-reader kubeconfig and the
  operator Device allowlist). Startup fails closed if any of them cannot be
  verified; there is never a silent isolated fallback.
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


def build_integrated(board: dict, clock):  # pragma: no cover - runtime only
    """-> (BoardVerifier evidence source, S4TMappingAuthority). Fails closed."""
    from federation.errors import FailClosedError
    from integrations.stack4things.adapter import (
        BackgroundEvidenceSource, IoTronicReader, KubectlDeviceReader, S4TEvidenceSource,
        S4TMappingAuthority, SourceAuthFailed, SourceUnavailable, read_secret_file)

    def path(key: str) -> str:
        return os.path.expanduser(str(board[key]))
    try:
        devices = KubectlDeviceReader(kubeconfig=path("kubeconfig"))
        authority = S4TMappingAuthority(devices=devices, allowed_devices=list(board["allowed_devices"]))
        reader = IoTronicReader(keystone_url=board["keystone_url"], iotronic_url=board["iotronic_url"],
                                username=board.get("username", "sdio-reader"),
                                project=board.get("project", "sdio-reader"),
                                password=read_secret_file(path("password_file")),
                                timeout_s=float(board.get("http_timeout_s", 3.0)))
        reader._authenticate()  # startup probe: Keystone reachable and credentials valid
        for name in authority.allowed_devices:
            devices.get(name)  # startup probe: Device API reachable with the reader SA
    except (KeyError, ValueError, OSError, PermissionError, SourceAuthFailed, SourceUnavailable) as exc:
        raise FailClosedError(f"integrated profile: board evidence source not usable ({type(exc).__name__}: {exc})")
    source = S4TEvidenceSource(authority=authority, boards=reader, clock=clock)
    bg = BackgroundEvidenceSource(source, interval_s=float(board.get("observer_interval_s", 1.0)), clock=clock)
    return bg.start(), authority


def peer_endpoints(cfg: dict) -> dict[str, tuple[str, int]]:
    """Operator-owned advertised peer brokers per destination domain (spec §6, amendment
    A4): ``[peer_endpoints] intersection-a = "intersection-a.lab:8883"``. Defaults to the
    spec example. Never taken from an agent or requester."""
    from federation.contracts import DEFAULT_PEER_ENDPOINTS
    out = dict(DEFAULT_PEER_ENDPOINTS)
    for domain, value in (cfg.get("peer_endpoints") or {}).items():
        host, _, port = str(value).rpartition(":")
        if domain not in out or not host or not port.isdigit():
            raise SystemExit(f"invalid [peer_endpoints] entry {domain} = {value!r}")
        out[domain] = (host, int(port))
    return out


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
    from federation.clocks import SystemClocks
    clock = SystemClocks()
    evidence, authority = None, None
    if profile is RunProfile.INTEGRATED:
        board = cfg.get("board")
        if not board:
            raise FailClosedError("integrated profile requires a [board] section")
        evidence, authority = build_integrated(board, clock)
        logging.getLogger("sdio.s4t").info("integrated profile: board evidence from IoTronic; allowlist=%s",
                                           list(authority.allowed_devices))
    store = SqliteStore(Path(cfg["sqlite"]["path"]), create_if_missing=args.init)
    store.open()
    board_cfg = cfg.get("board") or {}
    tick_s = float(cfg.get("coordinator", {}).get("tick_interval_s", 1.0))
    ttl_s = float(board_cfg.get("evidence_ttl_s", 10.0))
    if profile is RunProfile.INTEGRATED:
        from federation.board_verifier import min_safe_evidence_ttl
        need = min_safe_evidence_ttl(float(board_cfg.get("observer_interval_s", 1.0)), tick_s)
        if ttl_s < need:
            raise FailClosedError(f"[board] evidence_ttl_s={ttl_s} < {need}: source leases would be shorter "
                                  "than the agent poll interval (revision churn)")
    # refresh_interval_s=0: consume the newest background observation on EVERY tick (the
    # observer thread is what rate-limits Device/IoTronic calls).
    boards = BoardVerifier(profile=profile, evidence_source=evidence, clock=clock,
                           refresh_interval_s=0.0 if evidence is not None else 2.0, evidence_ttl_s=ttl_s)
    coord = Coordinator.create(store, profile=profile, boards=boards, clock=clock)
    coord.start()
    wamp = cfg["wamp"]
    snaps = SnapshotService(store=store, policy=coord.policy, boards=boards, reader=None)  # type: ignore[arg-type]
    from federation.wamp_service import build_transport
    transport = build_transport(wamp["coordinator_transport"], ca_file=wamp.get("ca_file"))
    run(coord, snaps, transport=transport, realm=wamp["realm"], authid=wamp["authid"],
        ticket=_secret(wamp), tick_interval_s=float(cfg.get("coordinator", {}).get("tick_interval_s", 1.0)),
        mapping_authority=authority, peer_endpoints=peer_endpoints(cfg))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
