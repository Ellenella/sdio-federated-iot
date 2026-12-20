# Windows edge runbook (A first; B uses the same steps with `-b` names)

Status: **written, not executed end to end.** It assumes the prerequisites below. Every step marked **[approval]** changes the machine; get the owner's go-ahead first. **[admin]** needs an elevated PowerShell. Replace `<...>`; never type angle brackets literally. Do not paste secrets into this file, logs, Git or chat.

## 0. Prerequisites (assumed)

| Item | Check |
|---|---|
| Repo at the shared commit, `.venv` on Python 3.12 (`uv venv --python 3.12` + `uv pip install -e ".[dev]"`) | `.\.venv\Scripts\python.exe --version` → 3.12.x |
| Windows B's `domain/mqtt_client.py` in the tree, exposing `connect_local_bus(...)` (see `domain/process.py`) | `python -c "from sdio_federated_iot.domain import mqtt_client"` |
| Mosquitto 2.1.x installed natively **[approval]** | `mosquitto -h` |
| Port 1883 free on loopback (WSL mosquitto disabled, Ubuntu approval 5) — or pick another local port and set `mqtt.local_port` | `scripts\windows\gate0-preflight.ps1` shows `127.0.0.1:1883 accepts=False` before the broker starts |
| Lab CA cert + Broker A server cert/key for `intersection-a.lab` (from the lab CA owner) | files exist, key ACL restricted |
| Hosts entries **[admin][approval]**: A `127.0.0.1 sdio-mgmt.lab`; B `<A_LAN_IP> sdio-mgmt.lab` and `<A_LAN_IP> intersection-a.lab` | `Resolve-DnsName sdio-mgmt.lab` |

Run the read-only preflight at the start of every session (the hotspot renumbers):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows\gate0-preflight.ps1
```

## 1. Local configuration (ignored by Git)

```powershell
Copy-Item configs\domain-a.example.yaml configs\domain-a.yaml
```

Edit only addresses/ports if needed. `configs/*.yaml` (non-example) is ignored.

## 2. Credentials (one account per role)

Secrets live in files under a private folder; environment variables hold only the **paths** (`common/secrets.py`).

```powershell
$dir = "$env:USERPROFILE\.sdio"; New-Item -ItemType Directory -Force $dir | Out-Null
icacls $dir /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" | Out-Null   # [approval] ACL change on your own folder
```

For each role create `<role>.json` = `{"username":"<role-id>","password":"<generated>"}` with a fresh random password (e.g. `python -c "import secrets;print(secrets.token_urlsafe(24))"`), without echoing it into shared logs:

| Role | Username | Env var (path to the JSON file) |
|---|---|---|
| sensor | `sensor-a` | `LOCAL_MQTT_CREDENTIALS_SENSOR` |
| controller | `controller-a` | `LOCAL_MQTT_CREDENTIALS_CONTROLLER` |
| light | `light-a` | `LOCAL_MQTT_CREDENTIALS_LIGHT` |
| agent | `agent-a` | `AGENT_MQTT_CREDENTIALS` (`mqtt.agent_credential_ref`) |
| requester | `requester-a` | `REQUESTER_MQTT_CREDENTIALS` |
| peer (Broker A peer listener; file lives on **B**) | `peer-b` | B: `PEER_B_MQTT_CREDENTIALS` |
| CA (public cert) | – | `LAB_CA_PATH` |
| WAMP ticket (from Ubuntu, out of band) | – | `WAMP_SECRET` |

```powershell
$env:LOCAL_MQTT_CREDENTIALS_SENSOR = "$dir\sensor.json"   # repeat per terminal/role
```

A process started with another role's file refuses to run (username check).

## 3. Broker A [approval]

1. Copy `configs\mosquitto\broker-a.conf.example` to `configs\mosquitto\broker-a.conf` (ignored) and fill `<ABS_PATH>`, `<A_LAN_IP>`.
2. Create the two password files with the same passwords as the JSON files. `-c` **creates/overwrites** — use it only for the first user of each file:

   ```powershell
   mosquitto_passwd -c configs\mosquitto\broker-a-local.passwd sensor-a
   mosquitto_passwd    configs\mosquitto\broker-a-local.passwd controller-a   # light-a, agent-a, requester-a
   mosquitto_passwd -c configs\mosquitto\broker-a-peer.passwd peer-b
   ```
3. Verify each option against the installed 2.1.x docs (template is unverified), then run in the foreground: `mosquitto -c configs\mosquitto\broker-a.conf -v`.
4. **[admin][approval]** Defender rule for the peer listener, scoped to B only (remove it after the lab):

   ```powershell
   New-NetFirewallRule -DisplayName "SDIO MQTT TLS 8883 from B" -Direction Inbound -Protocol TCP `
     -LocalPort 8883 -RemoteAddress <B_LAN_IP> -Action Allow -Profile Any
   # rollback: Remove-NetFirewallRule -DisplayName "SDIO MQTT TLS 8883 from B"
   ```

## 4. Gate 2 smoke tests (evidence: record the JSON output)

```powershell
# A, local roles — every line must have "pass": true
.\.venv\Scripts\python.exe -m sdio_federated_iot.evaluation.broker_smoke local --config configs\domain-a.yaml
# A, observe B's ingress for 60 s ...
.\.venv\Scripts\python.exe -m sdio_federated_iot.evaluation.broker_smoke observe --config configs\domain-a.yaml --seconds 60
# ... while on B: allowed marker must appear on A, forbidden ones must not, peer reads nothing
.\.venv\Scripts\python.exe -m sdio_federated_iot.evaluation.broker_smoke peer --config configs\domain-b.yaml
# WSS to Ubuntu's router, on A and on B (CA pinned, hostname checked)
.\.venv\Scripts\python.exe -m sdio_federated_iot.evaluation.wamp_smoke --config configs\domain-a.yaml
```

If Ubuntu still serves provisional-ubuntu-v1 URIs, pass `--deny-uri` explicitly and record that.

## 5. Local loop processes (one terminal each, this order)

```powershell
.\.venv\Scripts\python.exe -m sdio_federated_iot.domain.light --config configs\domain-a.yaml --run-id e1-a-001 --log-file logs\e1-a-001.jsonl
.\.venv\Scripts\python.exe -m sdio_federated_iot.domain.traffic_controller --config configs\domain-a.yaml --run-id e1-a-001 --log-file logs\e1-a-001.jsonl
.\.venv\Scripts\python.exe -m sdio_federated_iot.domain.sensor --config configs\domain-a.yaml --run-id e1-a-001 --log-file logs\e1-a-001.jsonl
```

Exit codes: 2 = credential problem, 3 = MQTT adapter missing, 130 = Ctrl+C. `logs/` is ignored by Git; copy sanitized excerpts to evidence deliberately.

## 6. E1 — local independence (spec §14.2)

1. Stop the **management** side only and record how (e.g. stop Crossbar/coordinator/reconciler in WSL, or `wsl --shutdown`; note that the latter also stops WSL's mosquitto). Do not power off or restart the Windows PC.
2. Run §5 on A and on B for **10 minutes**.
3. Check each log:

   ```powershell
   .\.venv\Scripts\python.exe -m sdio_federated_iot.evaluation.phase_check logs\e1-a-001.jsonl --config configs\domain-a.yaml --run-id e1-a-001
   ```

   Pass = `"ok": true`, controller mode `LOCAL_ONLY` throughout, no process exit. Also stop only the sensor for 30 s: within 5 s the controller sends the fixed green (`light_command` with `next_green_seconds` = fixed), and it returns when the sensor restarts.
4. Record: versions, config hash, start/stop times, clock state (W32Time), fault scope, checker output. One run is one run: report repetitions honestly.

## 7. Clean-up / rollback

Stop the processes (Ctrl+C) and the broker; remove the 8883 firewall rule; keep `%USERPROFILE%\.sdio` private or delete it after the lab; rotate any credential that was ever pasted anywhere.
