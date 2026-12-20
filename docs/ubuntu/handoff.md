# Handoff: Ubuntu management plane → Windows A / Windows B owners

```text
From / to:     Ubuntu WSL2 owner -> Windows A owner and Windows B owner
Date:          2026-12-17, updated 2026-12-20
Environment:   Ubuntu 22.04.5 on WSL2, mirrored networking, ON Windows A (not a third PC).
               Verified access: this WSL instance only. Nothing was run on native Windows A or on B.
Git:           branch ubuntu-management, local commits only (no push).
Contract:      sdio-spec-v1 = implementation-specification §8 + amendments A1-A8 (decided 2026-12-20 by
               Ubuntu, A and B). Live on the lab endpoint since 2026-12-20 19:13 CET.
Profile:       integrated in use (Phase 3 done; R10 local: 10/10 pass, runs 20261220T160002Z + 20261220T161524Z-linger).
Stack state:   2026-12-20 17:15: survived a real `wsl --shutdown` (linger on, no login needed); SDIO units RUNNING via
               systemd --user. S4T backend + provider RUNNING in K3s.
```

## 0. Update 2026-12-20, late (code freeze in force: no code or config changed)

- **Boot race found** (23:09 CET, cold WSL start; **fixed 23:40, see §0a**): Crossbar exceeded its 30 s `wait-socket` check, was restarted by systemd, but the coordinator and reconciler (`Requires=`) stayed down; the IOFlow kept a stale `Configured r35`. Started both by hand at 23:13 (`coordinator ready` 1 s later). Post-freeze fix: longer `wait-socket`, `Wants=` on the two dependents. Runbook §0 covers it.
- **R10 re-run under sdio-spec-v1:** `docs/report/evidence/r10/20261220T2216Z-specv1`, 9/9 pass (T10 not re-run).
- **R10 mapping lifecycle** (remove / incorrect / correct / IOFlow delete with board survival): `docs/report/evidence/r10-mapping/20261220T2231Z-mapping`, 4/4 pass (reference agents).
- **Two-PC flow was admitted on the verified identity:** `docs/report/evidence/r10-lan/` (r29–r35, read-only SQLite extract).
- **IOFlow re-applied:** `sdio/b-sensor-to-a-remote-1` now has UID `65715128-852b-4676-965a-4bc5cba2d64f`; revisions restart (next is 2). A and B need no change: they key on the uid+revision they're offered.
- **Runbook:** `docs/report/demo-runbook.md`. Report and presentation updated in the working tree (based on main b0d48f2).
- **Still open for an integrated result on two PCs:** R10a–c with the Windows agents (needs both operators), R10d with WSL2 stopped, E1 10-minute run.

## 0a. Notice to Windows A and Windows B: boot and router recovery fix (2026-12-20 23:40 CET)

**No interface change.** sdio-spec-v1 (URIs, payloads, errors), leases, the CA, certificate and
tickets, the WSS endpoint and the MQTT data path are all unchanged. You need to change nothing.

What changed on Ubuntu (code freeze lifted for this fix only):
- After a WSL restart the management plane now comes up by itself even if Crossbar is slow (the
  23:09 boot race).
- If Crossbar restarts, the coordinator stays up and rejoins within about 5 s of the router being
  back. Your agents see a dropped WSS connection. The coordinator then answers old session IDs
  with `sdio.error.stale_session`, as after a coordinator restart, so the agent must reconnect
  and call `register` again. Routes return on a new revision after both ACKs. Until then, leases
  expire locally as before.
- The IOFlow shows `ManagementUnreachable` (and `Degraded` after 10 s) while Crossbar is down.

Not yet tested with your agents: a Crossbar restart (`systemctl --user restart sdio-crossbar`).
A and B both reconnected after coordinator restarts in outage runs 1 and 2. If you want this
checked before the demo, it is one joint 2-minute run. Evidence: `docs/report/evidence/recovery/`.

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

## 6. Agent-facing contract: sdio-spec-v1 (live since 2026-12-20 19:13)

Spec §7.1, §8, §8.1, §8.2 and §9.4 as written, validated against the shared fixtures
(`tests/fixtures/contracts`, copied unchanged from main 2b92185). provisional-ubuntu-v1 is gone.

| Spec item | Served by the coordinator |
|---|---|
| URIs | Agent d calls `sdio.domain.{a\|b}.register / poll / ack / discover / snapshot`; registers `sdio.agent.{a\|b}.read_local`. Another domain's URI: `wamp.error.not_authorized` at the router. |
| register | `{agent_instance, resources[{id, kind, capability, schema, export, slot?}]}` -> `{session_id (UUID), poll_interval_seconds: 1}`. Unknown or missing keys, unknown kinds, exported inputs: `sdio.error.invalid` (A7; nothing is stored). |
| session | The UUID is bound to the connection that registered. Another UUID or another connection: `sdio.error.stale_session` (register again). A coordinator restart forgets all sessions. Liveness: 6 s without a valid poll. |
| poll | `{session_id, sensor_health[], route_health[]}` -> `{session_id, assignments[]}` (full set). Not authoritative: `sdio.error.unavailable` (keep deadlines). Health is stored: destination `accepted_count` + `last_valid_sample_age_ms` drive `dataFresh`. |
| assignment | Exactly the §8.2 keys. Coordinator fills `source_topic` / `ingress_topic` (§7.1), `peer_endpoint` from `[peer_endpoints]` in management.toml (intersection-a -> intersection-a.lab:8883), `max_age_seconds` 5, `lease_seconds` 1..10 (0 = omitted, A3). No offer_seq, no credentials. |
| ack | `{session_id, uid, revision, role, operation install\|remove, result, reason}`. One install ACK per revision; same-revision renewals need none (A2'). `result` other than `ok` withdraws that revision. Removal = absence from a successful poll, then `operation: remove` (idempotent). Unknown/retired revision: `sdio.error.stale_revision`. |
| order | Destination offered first; source only after the destination's install ACK; source lease capped by the destination's estimated expiry (served renewal - 2 s RPC timeout + lease). |
| discover | `{session_id, source_domain, capability, schema}` -> `{resources[{domain_id, resource_id, capability, schema, available}]}`; only exported, compatible sensors; `available` = domain live and sensor reported fresh. |
| snapshot | `{session_id, source_domain, resource_id, request_id}` -> coordinator calls `sdio.agent.{src}.read_local {resource_id, request_id}` (2 s) -> `{request_id, observation}` or `{request_id, error{code, message}}`; observation must be the requested resource and at most 5 s old. |
| target | The IOFlow `destinationTarget` is a SLOT; the destination must have registered a `controller-input` with that slot, else `Denied: destination input not registered`. Schema `traffic.observation.v1` only. |
| auth | WAMP ticket over WSS verified with the lab CA (A1); CA, certificate and tickets unchanged. |

Verified 2026-12-20 (single host, NOT LAN/Windows/R01-R10 evidence): isolated 184 passed;
venv 192 passed (8 host-mode on real Crossbar); probe 21/21 for both domains through
10.174.114.82:8443; reference agents A (`--local upstream-traffic`) + B (`--export sensor-b`) over
the LAN listener: Configured at revision 28 in ~3 s, 30 polls each, one revision, no ACK errors.

Ubuntu-internal deviations still open (not agent-facing): the reconciler uses
`sdio.coordinator.v1.sync_intents` / `flow_status` instead of `sdio.controller.sync`; the IOFlow
CRD shape is the Ubuntu one (flat source/destination fields), not spec §10/§9.2. The R10 evidence
(20261220T160002Z, T10 linger) was produced under provisional-ubuntu-v1 and should be re-run.

## 7. Approvals: given and remaining

Given on 2026-12-17 and used: venv install, loopback test router, CRD/RBAC/example apply, deletion of the old config.json, lab CA + tickets, Crossbar on LAN IP:8443. Mosquitto disable: done. Windows A already has a Defender rule allowing Broker A TLS 8883 from B (Windows A owner's change, not made from WSL).

Still needed: Hyper-V firewall change (Windows A owner), git push. (Auto-start via systemd user units + linger is done and verified across a WSL restart.)

## 8. Known limitations

- The WSS listener on the LAN address is live **before** the Hyper-V firewall scoping. Ticket auth + TLS protect it, but anyone on the hotspot can reach the TLS port, and K3s/Traefik remain exposed as before.
- After a WSL or Windows reboot the stack starts by itself (about 100 s). The coordinator fails closed and is restarted by systemd until IoTronic/Keystone answers (16 restarts on 2026-12-20). The reference agents do not auto-start: they are test tools, not part of the stack.
- The ROS `PYTHONPATH` in this shell breaks the venv, so the launcher and test commands clear it.
- Spec docs (`AGENTS.md`, `docs/implementation-*.md`) are still missing from the repo.
