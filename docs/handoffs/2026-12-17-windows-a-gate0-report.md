# Windows A → Ubuntu: Gate 0 read-only report (handoff items 3.1, 3.2, 3.4)

```text
From / to:    Windows A (native, PowerShell 5.1) -> Ubuntu WSL2 owner; copy to Windows B owner
Date:         2026-12-17
Changes made: NONE. All commands were read-only (one loopback TCP connect probe to 127.0.0.1).
Evidence:     host state on PC A only; nothing was run on PC B; no LAN test.
```

## 3.1 Addresses

| Item | Value |
|---|---|
| Windows A Wi-Fi | `10.174.114.82/24`, gateway `10.174.114.98`, SSID/profile "ella's A16 2", Windows network category **Public** |
| Windows B | **Unknown from A.** B was not on the hotspot at check time (A's neighbour table showed only the gateway). B must report its own address; `10.99.201.56` is stale. |
| DHCP reservations | Not checked (phone UI, user). Android hotspots usually do not support them: plan on per-session address discovery plus the `sdio-mgmt.lab` / `intersection-a.lab` hosts entries. |

## 3.2 Hyper-V firewall for the WSL VM

The plan's first command fails on this build: `Get-NetFirewallHyperVVMSetting` has **no `-PolicyStoreSourceType` parameter** (available: `Name, All, PolicyStore, GPOSession, …`). Working form:

```powershell
Get-NetFirewallHyperVVMSetting -PolicyStore ActiveStore -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
```

| Effective setting (ActiveStore) | Value |
|---|---|
| Enabled | True |
| DefaultInboundAction | **Block** |
| DefaultOutboundAction | Allow |
| LoopbackEnabled | True |
| AllowHostPolicyMerge | **True** |

(Without `-PolicyStore ActiveStore` the cmdlet shows every field `NotConfigured`, i.e. nothing is set explicitly; the values above are what is in effect.)

Hyper-V rules for the WSL creator ID: only the four WslCore defaults — inbound ICMPv4 (types 3, 11), ICMPv6 (135, 136, 1, 3), mDNS UDP 5353 IPv4/IPv6. **No TCP allow rule.**

Because `AllowHostPolicyMerge=True`, Windows Defender host rules also apply. Program-scoped rules (python.exe, node.exe, …) cannot match WSL processes; port-only rules can. Enabled inbound allow rules on Public/Any for TCP ports 22/80/443/6443/8080/8443/10250/1883/1884/8883:

| Rule | Port | Remote | Note |
|---|---|---|---|
| **WSL HTTP 8080** | 8080 | `10.99.201.0/24` | Created for the earlier B→WSL test; **stale subnet**. Propose removal (needs approval). |

Consequences for exposure-plan §3:

1. **`DefaultInboundAction Block` is already effective.** The proposed `Set-NetFirewallHyperVVMSetting … -DefaultInboundAction Block` is a no-op today (it would pin it in the local store, which is still reasonable as explicit intent).
2. The claim that 6443/10250/80/443/22 are LAN-exposed was measured **from inside WSL**, which does not traverse the inbound filter. With default Block and no matching allow rule they are probably closed from the LAN — **B must verify** (`Test-NetConnection 10.174.114.82 -Port 6443/10250/80/22` → fail).
3. The only change still needed is `New-NetFirewallHyperVRule SDIO-WSS-8443` (TCP 8443 from B's *current* address). Verify its parameters on this build before applying (approval required).

## 3.4 Ports 1883 / 1884 / 8443

| Check | Result |
|---|---|
| `Get-NetTCPConnection -State Listen -LocalPort 1883,1884,8443` (Windows) | **no Windows listener** |
| Windows Mosquitto service | not installed |
| TCP connect from Windows to `127.0.0.1:1883` | **succeeds** — this is WSL's mosquitto (WSL `ss -ltn`: `127.0.0.1:1883`, `[::1]:1883`) seen through mirrored loopback |
| `127.0.0.1:1884`, `127.0.0.1:8443` | refused |

So Ubuntu's diagnosis holds: native Mosquitto A cannot bind 1883 on loopback while WSL mosquitto runs. Options: Ubuntu approval 5 (disable WSL mosquitto), or run Broker A's local listener on another port (config `mqtt.local_port`). Decision pending with the user.

## Also observed

- W32Time on A: **Stopped**, start type Manual. Clock sync still open on both PCs.
- `.venv` is Python 3.14.4; uv-managed CPython 3.12.13 is present on A for the planned rebuild (not done).
