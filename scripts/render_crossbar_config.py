#!/usr/bin/env python3
"""Render the Crossbar template for this host (no secrets are written).

    python3 scripts/render_crossbar_config.py --bind-ip <A LAN IP> \
        --tls-dir ~/.config/sdio/tls --out ~/.config/sdio/crossbar/config.json

- Refuses wildcard binds and refuses to write inside the repository.
- --bind-ip must currently be assigned to a local interface (mirrored mode:
  the Windows A LAN address). Re-run after a DHCP address change; the
  certificate is issued for a DNS name so it does not change (see
  docs/ubuntu/exposure-and-certificate-plan.md).
- Validates the rendered result with validate_crossbar_config.py.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_crossbar_config import _strip_comments, validate  # noqa: E402


def local_addresses() -> set[str]:
    out = subprocess.run(["ip", "-o", "addr", "show"], capture_output=True, text=True, check=True).stdout
    return {line.split()[3].split("/")[0] for line in out.splitlines() if " inet" in line}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind-ip", required=True)
    ap.add_argument("--tls-dir", required=True, type=Path)
    ap.add_argument("--socket", default="/run/sdio/crossbar.sock")
    ap.add_argument("--port", type=int, default=8443, help="WSS port (8443 in the lab; tests use a free port)")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--also-loopback", action="store_true",
                    help="add a second WSS transport on 127.0.0.1:8443 for Windows A local clients "
                         "(mirrored mode shares loopback with Windows A); same cert/hostname")
    ap.add_argument("--host-mode-loopback-only", action="store_true",
                    help="HOST-MODE TESTING ONLY: allow --bind-ip 127.0.0.1 (no LAN listener). "
                         "Not usable for B; results are not LAN evidence")
    a = ap.parse_args()
    ip = ipaddress.ip_address(a.bind_ip)
    if ip.is_unspecified:
        sys.exit("refusing wildcard bind for the LAN transport")
    if ip.is_loopback and not (a.host_mode_loopback_only and a.bind_ip == "127.0.0.1"):
        sys.exit("refusing loopback bind for the LAN transport (use --host-mode-loopback-only for tests)")
    if a.host_mode_loopback_only and a.also_loopback:
        sys.exit("--also-loopback is redundant with --host-mode-loopback-only")
    if not ip.is_loopback and a.bind_ip not in local_addresses():
        sys.exit(f"{a.bind_ip} is not assigned to a local interface (address changed?)")
    out = a.out.expanduser().resolve()
    if ROOT in out.parents:
        sys.exit("refusing to write rendered config inside the repository")
    tls = a.tls_dir.expanduser().resolve()
    text = (ROOT / "config/crossbar/config.template.json").read_text()
    for k, v in {"@@BIND_IP@@": a.bind_ip, "@@TLS_KEY@@": str(tls / "server.key"),
                 "@@TLS_CERT@@": str(tls / "server.crt"), "@@TLS_CA@@": str(tls / "ca.crt"),
                 "@@SERVICE_SOCKET@@": a.socket}.items():
        text = text.replace(k, v)
    cfg = _strip_comments(json.loads(text))  # Crossbar rejects unknown keys such as _comment
    cfg["workers"][0]["transports"][0]["endpoint"]["port"] = a.port
    if a.also_loopback:
        lan = json.loads(json.dumps(cfg["workers"][0]["transports"][0]))
        lan["endpoint"]["interface"] = "127.0.0.1"
        cfg["workers"][0]["transports"].insert(1, lan)
    problems = validate(cfg, rendered=True)
    if problems:
        sys.exit("rendered config invalid: " + "; ".join(problems))
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    out.write_text(json.dumps(cfg, indent=2) + "\n")
    out.chmod(0o600)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
