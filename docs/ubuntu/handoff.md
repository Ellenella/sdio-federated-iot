# Handoff: Ubuntu management plane → Windows A / Windows B owners

```text
From / to:     Ubuntu WSL2 owner -> Windows A owner and Windows B owner
Date:          2026-12-17, updated 2026-12-20
Environment:   Ubuntu 22.04.5 on WSL2, mirrored networking, ON Windows A (not a third PC).
               Verified access: this WSL instance only. Nothing was run on native Windows A or on B.
Git:           branch ubuntu-management, local commits only (no push).
Contract:      provisional-ubuntu-v1 (NOT approved; needs sdio-contract-review with A and B).
Profile:       integrated in use (Phase 3 done; R10 local: 10/10 pass, runs 20261220T160002Z + 20261220T161524Z-linger).
Stack state:   2026-12-20 17:15: survived a real `wsl --shutdown` (linger on, no login needed); SDIO units RUNNING via
               systemd --user. S4T backend + provider RUNNING in K3s.
```

## 1. Milestone status

| # | Milestone | Status | Evidence level |
|---|---|---|---|
| M0 | Gate 0 inventory | done (earlier) | read-only |
| M1 | Coordinator, allocator, SQLite, reconciler logic | done, **92 isolated tests** | isolated |
| M2 | Real Crossbar: `crossbar check`, join, allowed/denied matrix | **done**, host-mode | host-mode (loopback) |
| M3 | Full route lifecycle through K8s → reconciler → Crossbar → coordinator → agents | **done**, host-mode | host-mode with K3s |
| M4 | Lab deployment: real CA/tickets, LAN listener, launcher | **done, running** | WSL-local probes only |
| M5 | Windows A/B connection (firewall, hosts, real agents) | **in progress** (2026-12-20): Windows A owner doing step 3–6 on PC A; B's files go by USB (§5) | — |
| M6 | E1–E4 integration experiments | not started (needs M5) | — |
| M7 | R09/R10 provider + joined lifecycle | **R09 done**; **R10 done locally** (2026-12-20, `docs/report/evidence/r10/README.md`: T1–T9 pass; T10 WSL restart (linger) pass in run `20261220T161524Z-linger`) | integrated, local K3s, reference agents |

## 2. What changed today

| Area | Change |
|---|---|
| Runtime | `.venv` (uv, Python 3.12.16): **crossbar 26.11.1, autobahn 26.11.2, twisted 26.10.0, txaio 26.11.1**, pytest 9.2.0 |
| Router config | Renderer now strips `_comment` keys (Crossbar rejects unknown keys), adds `--port` and adds `--host-mode-loopback-only` (tests only). `scripts/crossbar_check.py` runs Crossbar's own validator and prints the error that `crossbar check` swallows in 26.11.x. Ticket env syntax `${VAR}` is **verified**. Unset variables become `None` silently, so the launcher refuses to start unless all four tickets are set. |
| Coordinator runner | `wamp_service.build_transport()`: `unix:/path` (service socket) or `wss://` (CA-verified). Plain `ws://` over TCP is refused. `super_broker/main.py` now reads `coordinator_transport` (it previously read a non-existent `coordinator_url` key). |
| Reconciler runner | `src/sdio/controller/main.py` was empty; now implemented. Kubectl impersonates the reconciler ServiceAccount, so the least-privilege RBAC is what gates every call. |
| **Bug fixed** (reconciler) | `session.call()` was being invoked from the worker thread: the CALL went out but the reply was lost. It is now built on the loop thread. |
| **Bug fixed** (allocator) | On retarget to a *free* slot, the new revision was offered while the previous revision of the same flow was still retiring, so B briefly held two source grants. A new revision now waits until all earlier revisions of the flow are no longer effective. Regression test `test_retarget_to_free_slot_waits_for_previous_revision_removal` fails without the fix (mutation-checked). |
| Tools | `scripts/sdio_ref_agent.py`: reference agent + preflight probe (autobahn only; Windows-runnable). **Not** B's agent.py. `scripts/sdio_mgmt.sh`: render/start/stop/status. |
| K8s | Applied to local K3s: IOFlow CRD, `sdio-system` ns + reconciler SA/ClusterRole/Binding, `sdio` ns, example IOFlow `b-sensor-to-a-remote-1`. RBAC by impersonation: list/patch/patch-status = yes; create/update/delete/secrets = no. |
| Cleanup | Deleted superseded `config/crossbar/config.json` (it failed 16 checks). |
| Docs | `docs/ubuntu/provider-proposal.md` (R09/R10 path, proposal only). |

## 3. Tests actually run

| Command | Environment | Result |
|---|---|---|
| `python3 -m pytest -p no:cacheprovider -q -m isolated` | system Py 3.10, pytest 6.2.5 | **92 passed** (host-mode suite skipped) |
| `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -p no:cacheprovider -q` | venv Py 3.12 | **99 passed** (92 isolated + 7 host-mode) |
| `tests/hostmode/test_stack.py` | real Crossbar + coordinator + 2 ref agents, loopback/free port, throwaway creds (deleted) | 7 passed: validator, loopback-only bind, 18-check probe ×2, 8 refused joins, lifecycle (dest-first, no churn, retarget without overlap, cleanup), snapshot |
| Manual host-mode run with K3s (logs in the session scratchpad, not kept) | K8s → reconciler → Crossbar → coordinator → ref agents | Configured rev 1 → disable (removal ACKs, cleanupComplete) → re-enable rev 2 → retarget rev 3/5 → coordinator restart (polls non-authoritative, re-register, fresh rev) → **coordinator stop: source expired locally at 9.1 s, destination at 11.0 s** (lease + 2 s poll granularity) → **reconciler stop: renewals ended at ~30 s** (intent authority) → delete: removal ACKs, finalizer removed, object gone in ~5 s |
| Lab stack probe from WSL | `wss://sdio-mgmt.lab:8443/ws` dialled at 10.174.114.82 and 127.0.0.1, real tickets | 18/18 checks for each domain on both listeners. TLS to the bare IP is refused (no IP SAN). |

**None of this is R01–R10, LAN, Windows or provider evidence.** The probes ran inside WSL. Reaching the LAN address from WSL proves nothing about B. Clock: monotonic values are host-local only.

## 4. Running lab endpoint (for A and B)

| Key | Value |
|---|---|
| URL | `wss://sdio-mgmt.lab:8443/ws` |
| Realm | `sdio` |
| A's LAN address (WSL mirrored, today) | **10.174.114.82** |
| B's LAN address (reported 2026-12-20) | **10.174.114.56** (the only source allowed to 8443 once A's Hyper-V rule is in) |
| CA cert | `~/.config/sdio/tls/ca.crt` (public; copy it to A and B) |
| CA SHA-256 | `77:90:9A:EC:EB:14:C3:1C:BF:EA:07:FE:3D:4D:BC:58:3A:6E:0C:8C:75:72:06:C2:CF:E8:1B:49:39:E4:06:11` |
| Server cert | SAN `DNS:sdio-mgmt.lab` only, valid until 2027-03-17 |
| Tickets | `~/.config/sdio/secrets/intersection-a.ticket`, `intersection-b.ticket` (0600). **Deliver out of band, never via git or chat.** |
| Principals → roles | `intersection-a` → `agent-intersection-a`, `intersection-b` → `agent-intersection-b` |
| Operate | `scripts/sdio_mgmt.sh status | stop | start | render [IP]` |

If A's address changes: `scripts/sdio_mgmt.sh stop && scripts/sdio_mgmt.sh render && scripts/sdio_mgmt.sh start`, then B updates its hosts entry. The certificate stays the same.

## 5. Connection checklist (do in order)

**Ubuntu owner (this PC, WSL):**
1. ~~`sudo systemctl disable --now mosquitto`~~ **done** (checked 2026-12-20: inactive, disabled; rollback `sudo systemctl enable --now mosquitto`). 127.0.0.1:1883 is free for A's native Mosquitto.
2. Copy `ca.crt` + each domain's ticket file to its owner out of band. **B: the user copies `ca.crt` + `intersection-b.ticket` to PC B by USB.** CA, server certificate and tickets stay unchanged (agreed 2026-12-20).

**Windows A owner (admin PowerShell, on this same PC):**
3. Read-only reports from `exposure-and-certificate-plan.md` §3: Hyper-V firewall state and the 1883/1884/8443 listeners.
4. Add `127.0.0.1  sdio-mgmt.lab` to `C:\Windows\System32\drivers\etc\hosts`.
5. Hyper-V firewall: allow TCP 8443 **from B's IP only**, then `DefaultInboundAction Block` (plan §3; record the old value for rollback). Right now K3s 6443, kubelet 10250, Traefik 80/443 and the WSS 8443 listener are reachable on the LAN address until this is applied.
6. Preflight from A: `pip install autobahn`, then
   `python sdio_ref_agent.py probe --url wss://sdio-mgmt.lab:8443/ws --ca ca.crt --domain intersection-a --ticket-file intersection-a.ticket` → expect `"passed": true`.

**Windows B owner:**
7. ~~Report B's current IP~~ **10.174.114.56**. Add `10.174.114.82  sdio-mgmt.lab` to B's hosts file.
8. `Test-NetConnection 10.174.114.82 -Port 8443` must succeed. `-Port 6443`, `-Port 80` and `-Port 10250` must **fail**.
9. Run the same probe as step 6 with `--domain intersection-b` → `"passed": true`.
10. Wire `wamp_client.py` / `agent.py` to the contract (§6). Until then, `sdio_ref_agent.py agent --domain intersection-b --export sensor-b` can stand in for management-only checks (it moves no MQTT data).

**Then together:** register A's `remote-input-1` and B's `sensor-b`. The example IOFlow (currently `Denied: source resource absent from approved inventory`) should move to `Configured`. That is the start of E1–E4.

## 6. Contract points for A/B review (sdio-contract-review)

- Identifiers: `^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$` (e.g. `remote-input-1`, `sensor-b`).
- Inventory: `register({"inventory":[{"resource_id","kind","exportable":true|false,"metadata"}]})`. Export is default-deny.
- Poll serially, one outstanding poll per session. Only `outcome == "ok"` is authoritative. `not_registered` → register again, then poll. Errors/timeouts keep the current deadlines.
- **Process `removals` before `assignments`** in each reply, and ACK removals with `kind="removal"`.
- ACK every served install with `kind="install"` and its `offer_seq`, **after every renewal**.
- Deadline = local monotonic poll start + `lease_seconds` (max 10 s). Enforce it without WAMP. Forward only under a current source grant. The forwarder should check the deadline per sample, not per poll.
- `read_local(payload)`: echo `correlation_id`, return one observation within the timeout, never start a stream.
- `register` can fail with `wamp.error.no_such_procedure` for about 2 s after a management-plane restart (the agent rejoins before the coordinator re-registers). Treat it as non-authoritative: keep the current deadlines and retry every ~1 s. The reference agent does this (R10 run `20261220T155149Z` failed without it).
- `controller_sync`: reserved (agent-registered, coordinator-callable). Semantics still unconfirmed.

## 7. Approvals: given and remaining

Given on 2026-12-17 and used: venv install, loopback test router, CRD/RBAC/example apply, deletion of the old config.json, lab CA + tickets, Crossbar on LAN IP:8443. Mosquitto disable: done. Windows A already has a Defender rule allowing Broker A TLS 8883 from B (Windows A owner's change, not made from WSL).

Still needed: Hyper-V firewall change (Windows A owner), git push. (Auto-start via systemd user units + linger is done and verified across a WSL restart.)

## 8. Known limitations

- The WSS listener on the LAN address is live **before** the Hyper-V firewall scoping. Ticket auth + TLS protect it, but anyone on the hotspot can reach the TLS port, and K3s/Traefik remain exposed as before.
- After a WSL or Windows reboot the stack starts by itself (about 100 s). The coordinator fails closed and is restarted by systemd until IoTronic/Keystone answers (16 restarts on 2026-12-20). The reference agents do not auto-start: they are test tools, not part of the stack.
- The ROS `PYTHONPATH` in this shell breaks the venv, so the launcher and test commands clear it.
- Spec docs (`AGENTS.md`, `docs/implementation-*.md`) are still missing from the repo.
