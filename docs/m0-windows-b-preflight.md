# M0 network preflight — Windows B

Session: Windows B (Claude Code), native Windows, run 2026-12-16 ~15:43 UTC. All checks read-only. SSID, MAC/BSSID and hostnames are left out on purpose.
Milestone: [M0 in milestones-windows-b.md](milestones-windows-b.md#m0--prove-the-real-lan). Skill: `sdio-network-preflight`.

## Inventory (this PC)

| Item | Observed |
|---|---|
| OS | Windows 11 Pro 10.0.26300 |
| Access point | Android phone hotspot, 2.4 GHz ch. 6, WPA2-Personal, 802.11n, signal 97 % |
| B address | 10.99.201.56/24, DHCP (no reservation) |
| Gateway / DNS | 10.99.201.190 (the phone) |
| Windows network profile | **Public** |
| Firewall | Domain/Private/Public all enabled (default actions not overridden) |
| Other adapters | Hyper-V Default Switch 172.24.240.1/20; two link-local (169.254.x) adapters, not used |
| Python | `python` on PATH is **3.11.9** (Store); uv 0.13.14 has **3.12.16** (project pins 3.12) |
| Mosquitto | **Not installed** (no binary on PATH, no service) |
| Listeners on 1883/8883/8080/8443/443 | None (correct: B needs no peer ingress listener) |
| WSL | Installed with an Ubuntu distro on **B**. The project's Ubuntu manager runs on A; this one is not used for SDIO. |
| Windows Time service | **Stopped** (`w32tm /query /status` fails) |
| Clock offset vs time.windows.com | local ≈ **0.31–0.33 s behind** (3 samples) |
| Sleep timeout | **5 min on AC, 3 min on battery** |

## Check results

| Origin | Target | Protocol | Check | Result | Evidence time (UTC) | Blocker |
|---|---|---|---|---|---|---|
| B | 10.99.201.190:53 (phone) | TCP | Reach the access point | pass | 2026-12-16 15:43 | — |
| B | Neighbor table | ARP | Other hotspot clients visible | only the phone seen; Windows A not yet observed | 2026-12-16 15:43 | Need A online and its address |
| B | A temporary listener | TCP | Peer reachability / client isolation | **not run** | — | Needs A's address and a temporary listener on A (A owner) |
| B | A:8883 | MQTT 5 / TLS | Connect as scoped `peer-b`, cert SAN matches | **not run** | — | Needs Broker A, CA cert, `peer-b` credential (A owner); Mosquitto clients on B |
| B | A:8883 | MQTT 5 / TLS | Allowed write to B ingress; denied writes to A stable input and light commands | **not run** | — | As above |
| B | Ubuntu WSS via A | WAMP / WSS | Authenticated connect through selected WSL exposure | **not run** | — | Needs exposure mode, port, CA and B credential (Ubuntu owner) |
| B | Clock | NTP | Skew A↔B | **not run** | — | Needs A's offset measured the same way |

## Findings to resolve

1. **Clock not synchronised.** The Windows Time service is stopped and B is about 0.3 s behind. Freshness checks and any cross-host latency figures depend on this. Proposed fix (needs your OK, changes a system service): start the Windows Time service and resync, then re-measure on both A and B.
2. **Sleep will break tests.** B sleeps after 5 min (AC) / 3 min (battery). Proposed fix (needs your OK): disable sleep on AC for test sessions, and keep B on AC power.
3. **Network profile is Public.** Fine for B as a client (outbound only). On A it matters: A's inbound rule for 8883 must cover the profile A's hotspot connection actually has.
4. **No DHCP reservation.** Android hotspots usually cannot reserve addresses, so A's address may change. Configs must be refreshed after reconnecting, and A's server certificate SAN should match how B addresses it (hostname vs IP).
5. **Phone hotspot power saving.** Check on the phone that the hotspot does not switch off when idle, and whether it isolates clients (only a real B -> A TCP test proves this).
6. **Tooling.** Mosquitto (for `mosquitto_pub`/`mosquitto_sub` tests and Broker B) is not installed, and the default `python` is 3.11. Use `uv run` (3.12) for project code. Installing Mosquitto needs your OK.

## Update 2026-12-16 16:36 UTC

- User reports M0 done, with Windows A on the same hotspot.
- Re-checked from B: still on the same hotspot (10.99.201.56/24, gateway 10.99.201.190). Windows A **not seen** in B's neighbor table, so no B -> A traffic has happened from this PC yet.
- Windows Time service still stopped (the admin commands were not applied); offset still ≈ 0.32–0.33 s behind.
- No B-side evidence yet for the TCP, MQTT/TLS, ACL or WSS rows above, so they stay **not run**. M0 status: *reported done, B-side verification pending*.

## Update 2026-12-16 17:12–17:14 UTC — first B -> A tests

Windows A address given by the user: 10.99.201.82 (same /24 as B, same hotspot), test port 8080.

| Origin | Target | Protocol | Check | Result | Evidence time (UTC) | Blocker |
|---|---|---|---|---|---|---|
| B | 10.99.201.82 | ICMP | Ping | no reply (ICMP likely blocked by A's firewall; not needed) | 17:12:43 | — |
| B | 10.99.201.82:8080 | TCP | Peer reachability / client isolation | **pass** — hotspot does not isolate clients | 17:12:43 | — |
| B | 10.99.201.82:8080 | HTTP | Identify listener | plain HTTP, `SimpleHTTP/0.6 Python/3.10.12` (a temporary Python `http.server`); no TLS. Python 3.10.12 suggests it runs in A's Ubuntu WSL, i.e. the WSL exposure path may already work — to be confirmed by the A/Ubuntu owner | 17:13:58 | — |
| B | 10.99.201.82:8883 | TCP | Broker A MQTT/TLS port open | **fail** — closed / not reachable | 17:12:43 | Broker A not listening on LAN, or A firewall rule missing (A owner) |
| B | 10.99.201.82:1883 | TCP | Plain MQTT exposed to LAN | closed (correct: local MQTT must stay loopback-only) | 17:12:43 | — |
| B | A clock via HTTP `Date` | HTTP | Coarse A↔B skew | A ≈ **2–3 s behind B** (B itself ≈ 0.32 s behind NTP) | 17:14:05–17:14:14 | Both clocks need syncing before freshness/latency tests |
| B | 10.99.201.82:8080 | HTTP | Stability | 1 of 4 requests timed out, another took ≈ 5 s | 17:14:05–17:14:14 | Watch for hotspot/Wi-Fi power saving; re-test |

M0 status: **not complete**. Peer reachability is proven (multi-host). Still open: MQTT/TLS on A:8883 with `peer-b` and the ACL checks, Ubuntu WSS from B, and clock sync on both PCs.

## Combined M0 status (A-side report + B-side evidence), 2026-12-16

Windows A reported that the 8080 listener runs in **WSL with mirrored networking**. This confirms the guess above: B reaches a WSL service through A's host IP.

| Origin | Target | Listener | Result | Source of evidence | Meaning |
|---|---|---|---|---|---|
| Windows A | localhost:8080 | WSL | pass | A report | Local WSL path works (same-host only) |
| Windows B 10.99.201.56 | 10.99.201.82:8080 | WSL via mirrored networking | **pass** | A report + B test 17:12 UTC | No client isolation; WSL exposure through A's host IP works |
| Windows B | Native Windows A listener (any port) | Windows A | not run | — | Still needed: mirrored WSL traffic goes through the Hyper-V firewall, native Mosquitto A through the Windows firewall, so the WSL pass does not prove native A is reachable |
| Windows B | 10.99.201.82:8883 | Native Mosquitto A | **fail** (port closed) | B test 17:12 UTC | A's table says "not run"; B did try and got no connection. MQTT/TLS not proven |
| A and B | WSS on 10.99.201.82 | Crossbar in WSL | not run | — | WAMP/WSS not proven yet; Crossbar not started or port not given |
| A and B | Clocks | — | **fail** | B measurement | A ≈ 2–3 s behind B; B ≈ 0.32 s behind NTP; time service stopped on B |

M0 remains **in progress**: 1 of 6 checks proven across both PCs.

## Next steps

- From the Windows A owner: A's current address, a temporary TCP listener port, and whether Broker A on 8883 is up with a `peer-b` identity and CA certificate.
- From the Ubuntu owner: chosen WSL exposure (mirrored or port proxy), WSS host/port, CA certificate and B's WAMP credential.
- Then re-run the not-run rows from B and mark M0 pass, fail or blocked.
