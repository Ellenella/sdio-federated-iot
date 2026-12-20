# Running Windows B

Environment: native Windows B, project `.venv` (Python 3.12). Rules: [AGENTS.md](../AGENTS.md). State and open items: [handoff](handoff-windows-b.md), [milestones](milestones-windows-b.md).

## Tests (no network, no secrets)

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
```

About 2 min. `tests/unit` is isolated/mock. `tests/same_host` starts real Mosquitto brokers and loopback stubs on 127.0.0.1 and is same-host evidence only. Without the `.venv` libraries or Mosquitto the same-host tests skip.

## Start the local broker (B's own, loopback only)

The Windows Mosquitto service is stopped and set to Manual; use the helper, which runs a normal background process on `127.0.0.1:1883` with `configs/mosquitto/broker-b.acl`:

```powershell
.venv\Scripts\python.exe scripts\b_local_broker.py setup
.venv\Scripts\python.exe scripts\b_local_broker.py start
.venv\Scripts\python.exe scripts\b_local_broker.py status
.venv\Scripts\python.exe scripts\b_local_broker.py stop
```

`setup` runs once. It writes generated passwords (hashed in `.local\passwords`; plain text only in `.local\b-local.env` and `.local\a-owned-roles.env`) into the Git-ignored `.local\` folder and refuses to overwrite. `a-owned-roles.env` holds the sensor, controller and light passwords for Windows A's processes: hand them over through a private channel, never chat or Git. `start` refuses to run if port 1883 is already taken, and `stop` only stops the process the helper started.

Load the generated agent and requester credentials into the current PowerShell session:

```powershell
Get-Content .local\b-local.env | ForEach-Object { $n, $v = $_ -split '=', 2; Set-Item "env:$n" $v }
```

## Start the agent and request a snapshot

Copy `configs/domain-b.example.yaml` to `configs/domain-b.local.yaml` (Git-ignored) or into `.local\` and set the real peer host, WSS URL and CA file. Provide credentials through environment variables named in the config; never put them in a file or a command history you share:

`LOCAL_MQTT_AGENT_B`, `LOCAL_MQTT_REQUESTER_B`, `PEER_MQTT_PEER_B`, `WAMP_SECRET_B`, `LAB_CA_PATH` (path to the CA certificate).

```powershell
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m sdio_federated_iot.domain.agent --config configs\domain-b.local.yaml
```

In another window, with `LOCAL_MQTT_REQUESTER_B` set:

```powershell
.venv\Scripts\python.exe -m sdio_federated_iot.domain.request --config configs\domain-b.local.yaml --source intersection-a
```

The agent keeps running locally if the WAMP router is unreachable and retries with a bounded backoff. Stop it with Ctrl+C.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `environment variable ... is not set` | a credential or CA variable named in the config is missing |
| `connect failed: TimeoutError` to the peer | broker down, port closed, or a certificate/hostname problem (certificate errors show only as timeouts; dial the name in the certificate SAN) |
| `could not join the WAMP realm` | router unreachable, wrong CA/hostname, or wrong secret; check the router log |
| No observations forwarded | route not granted, export off, lease expired, sample older than 5 s, or clocks differ by more than the allowed skew |
| A subscription seems granted but nothing arrives | Mosquitto grants the SUBACK but delivers nothing without ACL read access; check the ACL file |
