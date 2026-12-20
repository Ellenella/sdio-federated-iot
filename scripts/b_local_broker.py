"""Set up, start and stop Windows B's own local Mosquitto broker (loopback only).

    python scripts/b_local_broker.py setup     # generate passwords + config under .local/ (never overwrites)
    python scripts/b_local_broker.py start     # start as a normal background process, not the Windows service
    python scripts/b_local_broker.py status
    python scripts/b_local_broker.py stop      # stops only the process this script started

Generated credentials live in the Git-ignored .local/ folder. Nothing is printed except user names.
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USERS = ("sensor-b", "controller-b", "light-b", "agent-b", "requester-b")
ENV_REFS = {"agent-b": "LOCAL_MQTT_AGENT_B", "requester-b": "LOCAL_MQTT_REQUESTER_B"}
DEFAULT_PORT = 1883


def find_mosquitto_dir() -> Path:
    for candidate in (Path(os.environ.get("MOSQUITTO_DIR", "")), Path(r"C:\Program Files\mosquitto")):
        if (candidate / "mosquitto.exe").is_file():
            return candidate
    raise SystemExit("mosquitto.exe not found (set MOSQUITTO_DIR)")


def setup(local: Path = ROOT / ".local", port: int = DEFAULT_PORT, acl: Path = ROOT / "configs/mosquitto/broker-b.acl") -> None:
    local.mkdir(exist_ok=True)
    (local / ".gitignore").write_text("*\n", encoding="utf-8")
    conf, passwords, env = local / "broker-b.conf", local / "passwords", local / "b-local.env"
    if conf.exists() or passwords.exists() or env.exists():
        raise SystemExit(f"{local} already set up; delete it deliberately to regenerate")
    exe = find_mosquitto_dir() / "mosquitto_passwd.exe"
    generated = {user: secrets.token_urlsafe(18) for user in USERS}
    for i, (user, password) in enumerate(generated.items()):
        subprocess.run([str(exe), "-b", *(["-c"] if i == 0 else []), str(passwords), user, password],
                       check=True, capture_output=True)
    env.write_text("".join(f"{ref}={generated[user]}\n" for user, ref in ENV_REFS.items()), encoding="utf-8")
    # Per-role passwords for the sensor, controller and light belong to Windows A's processes; keep them separate.
    (local / "a-owned-roles.env").write_text(
        "".join(f"{user}={generated[user]}\n" for user in ("sensor-b", "controller-b", "light-b")), encoding="utf-8")
    lines = [f"listener {port} 127.0.0.1", "allow_anonymous false", f"password_file {passwords}",
             f"acl_file {acl}", "persistence false"]
    conf.write_text("\n".join(lines).replace("\\", "/") + "\n", encoding="utf-8")
    print(f"created {local} for users: {', '.join(USERS)}")


def _listening(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), 0.3).close()
        return True
    except OSError:
        return False


def _port(local: Path) -> int:
    for line in (local / "broker-b.conf").read_text(encoding="utf-8").splitlines():
        if line.startswith("listener "):
            return int(line.split()[1])
    raise SystemExit("no listener in broker-b.conf")


def _pid(local: Path) -> int | None:
    path = local / "broker.pid"
    return int(path.read_text()) if path.is_file() else None


def _is_ours(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True).stdout
    return "mosquitto.exe" in out.lower()


def start(local: Path = ROOT / ".local") -> None:
    if not (local / "broker-b.conf").is_file():
        raise SystemExit("run setup first")
    port = _port(local)
    if _listening(port):
        raise SystemExit(f"port {port} is already in use; not starting (another broker or the Mosquitto service?)")
    exe = find_mosquitto_dir() / "mosquitto.exe"
    log = open(local / "broker.log", "a")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen([str(exe), "-c", str(local / "broker-b.conf")], stdout=log, stderr=log, creationflags=flags)
    (local / "broker.pid").write_text(str(proc.pid))
    for _ in range(50):
        if _listening(port):
            print(f"broker running on 127.0.0.1:{port} (pid {proc.pid})")
            return
        time.sleep(0.1)
    raise SystemExit("broker did not start; see .local/broker.log")


def status(local: Path = ROOT / ".local") -> None:
    pid = _pid(local) if local.is_dir() else None
    running = pid is not None and _is_ours(pid)
    print(f"pid={pid} running={running} listening={_listening(_port(local)) if (local / 'broker-b.conf').is_file() else False}")


def stop(local: Path = ROOT / ".local") -> None:
    pid = _pid(local)
    if pid is None or not _is_ours(pid):
        print("no broker started by this script is running")
        return
    # A windowless background process ignores the polite request, so ask once and then force it.
    # Safe here: the pid was started by this script, was just confirmed to be mosquitto.exe, and persistence is off.
    for force in (False, True):
        subprocess.run(["taskkill", *(["/F"] if force else []), "/PID", str(pid)], capture_output=True)
        for _ in range(20):
            if not _is_ours(pid):
                (local / "broker.pid").unlink(missing_ok=True)
                print("stopped")
                return
            time.sleep(0.1)
    raise SystemExit(f"pid {pid} did not exit")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("setup", "start", "status", "stop"))
    {"setup": setup, "start": start, "status": status, "stop": stop}[parser.parse_args(argv).command]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
