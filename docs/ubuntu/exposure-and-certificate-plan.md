# Proposed exposure and certificate plan (Ubuntu WSS endpoint)

Status: **PROPOSAL.** Nothing here has been executed. Every step marked *approval* needs explicit sign-off. Steps marked *Windows A owner* or *Windows B owner* run on those machines, never from WSL.

## 1. Choose one path: mirrored networking (recommended)

| | Mirrored (recommended) | Scoped NAT port-forward (fallback only) |
|---|---|---|
| State today | **Already active** (`wslinfo`: mirrored) | Would need switching WSL to NAT, which is a networking-mode change |
| How B reaches WSS | WSL listener on Windows A's LAN IP:8443 | `netsh interface portproxy` A:8443 → WSL eth0 IP:8443 |
| Moving parts | Hyper-V firewall rule (Windows A) | portproxy + Windows Defender rule + WSL IP refresh every boot |
| Risk | Every non-loopback WSL listener is a LAN candidate (6443/10250/80/443/22 today), so the firewall must default-deny | WSL IP changes, stale forwards, two firewall layers |

Recommendation: **keep mirrored** and pair it with a default-deny Hyper-V firewall for the WSL VM that allows only TCP 8443 from the lab peers. Use NAT only if the Windows A owner can't manage Hyper-V firewall rules. Its procedure is in §6.

## 2. What is exposed

- **Only** `wss://<name>:8443/ws`, the Crossbar web transport. It's TLS-only, ticket auth, agent principals only, all permissions `match=exact`, and its only path is `ws`.
- The coordinator and reconciler join over a **Unix socket** (`/run/sdio/crossbar.sock`). It's not reachable from Windows, unlike WSL `127.0.0.1` under mirrored mode.
- Not exposed: Kubernetes API, kubelet, SQLite, Traefik, NodePorts, Mosquitto, sshd. The existing K3s 6443/10250 and Traefik 80/443 exposure must be closed at the Hyper-V firewall (§3). A K3s reconfiguration (`--disable traefik`, kubelet/API bind options) is a separate, optional change that would need approval.
- Port 8443 is free on the host. Traefik's internal `websecure` 8443 is in the pod network namespace and doesn't conflict. The later K3s NodePort **30443** is also free, but it would be a second exposure. It must be re-tested separately and needs the same firewall scoping, because a NodePort binds the node IP, which is the mirrored LAN IP.

## 3. Hyper-V firewall (Windows A owner, admin PowerShell, approval)

Read-only first. Report the output to the Ubuntu owner:

```powershell
Get-NetFirewallHyperVVMSetting -PolicyStoreSourceType Hypervisor -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
Get-NetFirewallHyperVRule -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
Get-NetTCPConnection -State Listen -LocalPort 1883,1884,8443 -ErrorAction SilentlyContinue | Select LocalAddress,LocalPort,OwningProcess
```

Proposed change, applied only after approval. Verify the cmdlet parameters on the actual Windows build first:

```powershell
# Allow ONLY the project WSS from Windows B (fill in B's confirmed address).
New-NetFirewallHyperVRule -Name 'SDIO-WSS-8443' -DisplayName 'SDIO WSS 8443 from Windows B' `
  -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' `
  -Protocol TCP -LocalPorts 8443 -RemoteAddresses <B_LAN_IP> -Action Allow
# Default-deny everything else inbound to the WSL VM (closes 6443/10250/80/443/22 from the LAN).
Set-NetFirewallHyperVVMSetting -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -DefaultInboundAction Block
```

Rollback: `Remove-NetFirewallHyperVRule -Name 'SDIO-WSS-8443'`, then restore the recorded `DefaultInboundAction`.

Check: from B, `Test-NetConnection <A_LAN_IP> -Port 8443` succeeds once the listener exists, while `-Port 6443` and `-Port 80` fail. Don't disable the Windows or Hyper-V firewall globally.

## 4. Names and addresses (address refresh)

The LAN address has already changed (10.99.201.82 → 10.174.114.82), so **don't put IP SANs in the certificate**. Use one lab name and pin it per host:

| Host | Hosts-file entry | Why |
|---|---|---|
| Windows B | `<A_LAN_IP>  sdio-mgmt.lab` | Reaches the WSL listener on A's LAN address (mirrored). |
| Windows A | `127.0.0.1  sdio-mgmt.lab` | Mirrored mode shares loopback. Reaching WSL via A's own LAN IP isn't reliable without `.wslconfig` changes (not proposed). Needs the renderer's `--also-loopback` transport. |

The `.lab` name doesn't resolve anywhere by itself. It works only through these explicit hosts entries, which their owners make.

When Windows A's address changes:

1. `bash scripts/gate0_inventory.sh` reads the new address.
2. `python3 scripts/render_crossbar_config.py --bind-ip <new> --tls-dir ~/.config/sdio/tls --out ~/.config/sdio/crossbar/config.json [--also-loopback]`, then restart Crossbar. The renderer refuses wildcard or non-local addresses and refuses to write inside the repo.
3. The Windows B owner updates the hosts entry.
4. If B's address changed, the Windows A owner updates `-RemoteAddresses` on the Hyper-V rule.
5. The certificate stays the same.

A DHCP reservation on the hotspot/router, where it's supported, removes steps 2–4.

## 5. Certificates and secrets (approval: creates credentials)

- A private lab CA. Its key stays in WSL under `~/.config/sdio/ca/` (0700/0600), outside the repo.
- The server cert has SAN `DNS:sdio-mgmt.lab` **only**, EKU serverAuth, 90-day validity, and key `~/.config/sdio/tls/server.key` (0600).
- Clients trust **the lab CA only for this connection**: `ssl.create_default_context(cafile=ca.crt)`, with hostname checking on. Don't import it into the global Windows store, and never use `verify=False` or `CERT_NONE`.
- Proposed commands (not run):

```bash
umask 077; mkdir -p ~/.config/sdio/{ca,tls}
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 \
  -subj "/CN=SDIO Lab CA" -keyout ~/.config/sdio/ca/ca.key -out ~/.config/sdio/tls/ca.crt \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=sdio-mgmt.lab" \
  -keyout ~/.config/sdio/tls/server.key -out ~/.config/sdio/tls/server.csr
openssl x509 -req -in ~/.config/sdio/tls/server.csr -CA ~/.config/sdio/tls/ca.crt -CAkey ~/.config/sdio/ca/ca.key \
  -CAcreateserial -days 90 -out ~/.config/sdio/tls/server.crt \
  -extfile <(printf "subjectAltName=DNS:sdio-mgmt.lab\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature\nbasicConstraints=critical,CA:FALSE")
openssl verify -CAfile ~/.config/sdio/tls/ca.crt ~/.config/sdio/tls/server.crt
```

- **Tickets.** There's one random ticket per principal (`intersection-a`, `intersection-b`, `sdio-coordinator`, `sdio-reconciler`), for example `python3 -c 'import secrets;print(secrets.token_urlsafe(32))'`. Crossbar reads them from env (`SDIO_TICKET_*`). The env-substitution syntax must be verified on the installed Crossbar version. Each Windows owner gets only their own ticket, out of band (not through git or chat logs). Rotation means generating a new ticket, updating the env and restarting.
- Possible hardening, after the Windows B owner agrees: `cryptosign` (Ed25519) instead of tickets, which needs PyNaCl on both sides.

## 6. NAT fallback (only if mirrored is rejected)

This needs approval for the WSL networking change. The Windows A owner runs it as admin:

```powershell
$wsl = (wsl.exe -d Ubuntu -- ip -4 -o addr show eth0) -replace '.*inet (\S+)/.*','$1'
netsh interface portproxy add v4tov4 listenaddress=<A_LAN_IP> listenport=8443 connectaddress=$wsl connectport=8443
New-NetFirewallRule -DisplayName 'SDIO WSS 8443' -Direction Inbound -Protocol TCP -LocalPort 8443 -RemoteAddress <B_LAN_IP> -Action Allow
```

Refresh: re-run the first two lines after every WSL restart. Cleanup: `netsh interface portproxy delete v4tov4 listenaddress=<A_LAN_IP> listenport=8443` and `Remove-NetFirewallRule -DisplayName 'SDIO WSS 8443'`. The K3s NodePort inside WSL is **not** exposed through this path.

## 7. Preflight matrix (all NOT RUN)

| Origin | Target | Protocol | Check | Result | Blocker |
|---|---|---|---|---|---|
| Ubuntu | local 8443 | TCP | listener bound to A LAN IP only (`ss -ltn`) | not run | Crossbar not installed, no cert |
| Windows A | `sdio-mgmt.lab:8443` → 127.0.0.1 | WSS/TLS | handshake + hostname verified with lab CA | not run | cert, hosts entry, A client |
| Windows B | `<A_LAN_IP>:8443` | TCP | `Test-NetConnection` | not run | firewall decision, listener |
| Windows B | `sdio-mgmt.lab:8443` | WSS/TLS | handshake + hostname verified with lab CA | not run | same |
| Windows B | `<A_LAN_IP>:6443`, `:80`, `:10250` | TCP | must **fail** | not run | firewall change |
| Windows B | realm `sdio` | WAMP | ticket join as `intersection-b`; denied: `register sdio.agent.v1.intersection-a.read_local`, `call sdio.coordinator.v1.sync_intents`, call to an unrelated URI | not run | Crossbar + B client |
| Windows A | `localhost:1883` | MQTT | reaches **native** Mosquitto A, not the WSL broker | not run | WSL mosquitto still enabled |

**B → Ubuntu WSS acceptance and integrated provider acceptance are explicitly out of scope until these rows pass.**
