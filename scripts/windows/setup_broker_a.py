"""Generate Broker A's local lab material (Windows A only).

Creates, under ``.local/broker-a/`` (Git-ignored; refuses to overwrite):

* ``tls/``: a dedicated MQTT peer CA (``peer-ca.crt`` is public; give it to B)
  and the Broker A server certificate for ``intersection-a.lab`` (SAN DNS only).
* ``creds/<user>.json``: one ``{"username","password"}`` file per role:
  sensor-a, controller-a, light-a, agent-a, requester-a, and ``peer-b.json``
  (carry it to B out of band; never via Git or chat).
* ``local.passwd`` / ``peer.passwd``: Mosquitto ``$7$`` hashes (Python writer).
* ``broker-a.conf``: loopback listener for local roles + TLS listener on A's
  LAN address for peer-b only, using the reviewed ACLs in ``configs/mosquitto``.
* ``a-local.env.ps1``: sets the credential *reference* variables to file paths.

No secret is printed. Usage::

    .venv\\Scripts\\python.exe scripts\\windows\\setup_broker_a.py --lan-ip 10.174.114.82 [--local-port 1884]
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import json
import secrets
import subprocess
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
from sdio_federated_iot.common.mosquitto_passwd import write_password_file  # noqa: E402

LOCAL_USERS = ("sensor-a", "controller-a", "light-a", "agent-a", "requester-a")
PEER_USERS = ("peer-b",)
SERVER_NAME = "intersection-a.lab"
# Credential reference variables (common/secrets.py) -> credential file.
ENV_REFS = {
    "LOCAL_MQTT_CREDENTIALS_SENSOR": "sensor-a",
    "LOCAL_MQTT_CREDENTIALS_CONTROLLER": "controller-a",
    "LOCAL_MQTT_CREDENTIALS_LIGHT": "light-a",
    "AGENT_MQTT_CREDENTIALS": "agent-a",
    "REQUESTER_MQTT_CREDENTIALS": "requester-a",
}


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SDIO lab"), x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_tls(folder: Path, days: int) -> None:
    folder.mkdir()
    now = datetime.datetime.now(datetime.timezone.utc)
    start, end = now - datetime.timedelta(hours=1), now + datetime.timedelta(days=days)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = _name("SDIO MQTT peer CA (Windows A)")
    ca = (
        x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder().subject_name(_name(SERVER_NAME)).issuer_name(ca_name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(SERVER_NAME)]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    pem, pkcs8, none = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    (folder / "peer-ca.crt").write_bytes(ca.public_bytes(pem))
    (folder / "peer-ca.key").write_bytes(ca_key.private_bytes(pem, pkcs8, none))
    (folder / f"{SERVER_NAME}.crt").write_bytes(server.public_bytes(pem))
    (folder / f"{SERVER_NAME}.key").write_bytes(key.private_bytes(pem, pkcs8, none))
    fp = ca.fingerprint(hashes.SHA256()).hex(":").upper()
    print(f"peer CA SHA-256 fingerprint: {fp}")


def restrict(folder: Path) -> None:
    """Owner-only ACL on the whole folder (Windows); no-op elsewhere.

    Grants by SID: on PC A the bare user name equals the computer name and
    resolves to the machine-domain principal, which locks the user out.
    """
    if sys.platform != "win32":
        return
    sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True)
    sid = sid.stdout.strip().split(",")[-1].strip('"')
    # Explicit inheritable grant on the folder, then cut inheritance from its
    # parent: every file below inherits only this user's entry.
    subprocess.run(["icacls", str(folder), "/grant:r", f"*{sid}:(OI)(CI)F", "/Q"], check=True, capture_output=True)
    subprocess.run(["icacls", str(folder), "/inheritance:r", "/Q"], check=True, capture_output=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--lan-ip", required=True, help="A's current Wi-Fi address (rediscover each session)")
    p.add_argument("--local-port", type=int, default=1884, help="loopback port for local roles (1883 is held by WSL)")
    p.add_argument("--peer-port", type=int, default=8883)
    p.add_argument("--days", type=int, default=60, help="certificate lifetime")
    p.add_argument("--out", type=Path, default=ROOT / ".local" / "broker-a")
    a = p.parse_args(argv)
    ip = ipaddress.ip_address(a.lan_ip)
    if not ip.is_private:
        p.error("--lan-ip must be a private LAN address")
    out: Path = a.out
    if out.exists():
        print(f"{out} already exists; delete it deliberately to regenerate", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    (out.parent / ".gitignore").write_text("*\n", encoding="utf-8")
    out.mkdir()

    make_tls(out / "tls", a.days)
    creds = out / "creds"
    creds.mkdir()
    generated = {u: secrets.token_urlsafe(24) for u in (*LOCAL_USERS, *PEER_USERS)}
    for user, password in generated.items():
        (creds / f"{user}.json").write_text(json.dumps({"username": user, "password": password}), encoding="utf-8")
    write_password_file(out / "local.passwd", {u: generated[u] for u in LOCAL_USERS})
    write_password_file(out / "peer.passwd", {u: generated[u] for u in PEER_USERS})

    acl = ROOT / "configs" / "mosquitto"
    tls = out / "tls"
    conf = [
        "# Generated by scripts/windows/setup_broker_a.py; local only, never commit.",
        "per_listener_settings true",
        "persistence false",
        "max_queued_messages 100",
        "max_inflight_messages 20",
        "message_size_limit 8192",
        "connection_messages true",
        "log_type error", "log_type warning", "log_type notice",
        "",
        "# Local roles, loopback only",
        f"listener {a.local_port} 127.0.0.1",
        "allow_anonymous false",
        f"password_file {out / 'local.passwd'}",
        f"acl_file {acl / 'broker-a-local.acl'}",
        "",
        "# peer-b only, TLS, on A's LAN address (firewall: allow from B's address only)",
        f"listener {a.peer_port} {ip}",
        "allow_anonymous false",
        f"password_file {out / 'peer.passwd'}",
        f"acl_file {acl / 'broker-a-peer.acl'}",
        f"cafile {tls / 'peer-ca.crt'}",
        f"certfile {tls / (SERVER_NAME + '.crt')}",
        f"keyfile {tls / (SERVER_NAME + '.key')}",
        "tls_version tlsv1.2",
        "require_certificate false",
    ]
    (out / "broker-a.conf").write_text("\n".join(conf).replace("\\", "/") + "\n", encoding="utf-8")

    env = [f"$env:{ref} = '{creds / (user + '.json')}'" for ref, user in ENV_REFS.items()]
    env.append(f"$env:PEER_CA_PATH = '{tls / 'peer-ca.crt'}'")
    (out / "a-local.env.ps1").write_text("\n".join(env) + "\n", encoding="utf-8")
    restrict(out)
    print(f"created {out}: users {', '.join(generated)}; local 127.0.0.1:{a.local_port}, peer {ip}:{a.peer_port}")
    print(f"for B (out of band): {tls / 'peer-ca.crt'} and {creds / 'peer-b.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
