# Live demonstration runbook: Kubernetes → Crossplane → Stack4Things → SDI/O → direct B→A MQTT

Date: 2026-12-21. This is the only copy of the demonstration commands; the slides are in
[presentation.md](presentation.md). The Ubuntu steps were run on this host on 2026-12-20 with the
outputs shown, unless a step is marked **(not yet run with the Windows agents)**.

Three terminals: **U** = Ubuntu WSL2 on PC A (`cd ~/DS/sdio-federated-iot`), **A** = Windows A
PowerShell, **B** = Windows B PowerShell.

Names used below are the installed ones:

| Item | Value |
|---|---|
| SDI/O systemd user units | `sdio-crossbar`, `sdio-coordinator`, `sdio-reconciler` |
| Management config | `~/.config/sdio/management.toml` (`run_profile = "integrated"`) |
| Logs | `~/.local/state/sdio/logs/{crossbar,coordinator,reconciler}.log` |
| SQLite (coordinator only) | `~/.local/state/sdio/coordinator.sqlite3` |
| IOFlow | `sdio/b-sensor-to-a-remote-1` (`kubernetes/examples-ioflow-b-to-a.yaml`). UID `65715128-852b-4676-965a-4bc5cba2d64f` since 2026-12-20 23:28 CET (re-applied in the R10 mapping run), last used revision 5, so the next is 6 (the old flow ended at r42) |
| Crossplane managed resource | `devices.iot.s4t.crossplane.io/sdio-r09-board-1` (cluster-scoped) |
| Provider | `deploy/provider-s4t` in namespace `sdio-s4t-provider`; ProviderConfig `s4t-provider-domain` |
| Stack4Things (namespace `default`) | `iotronic-conductor`, `iotronic-wagent`, `keystone`, `crossbar`, `iotronic-db`, `rabbitmq`, `lightning-rod-r09` |
| Verified identity | Device UID `178a76b8-f0e3-4b05-8dac-166e66655869` ↔ IoTronic board `6ea93a59-c19a-4084-bcf4-c2373d54a6c1` ↔ `intersection-b/sensor-b` |

Every `.venv` command clears `PYTHONPATH` (the shell exports a ROS path that breaks the venv).
Define once in **U**:

```bash
cd ~/DS/sdio-federated-iot
OP='env -u PYTHONPATH .venv/bin/python scripts/sdio_operator.py'
```

---

## Presenter sequence (about 10 min)

One operator per PC. Do §§0–5 before the audience arrives. Keep both PCs close to the hotspot.

| Step | Time | Section | What to show |
|---|---|---|---|
| 1. Infrastructure identity | 2 min | §§2–4 | the same board ID in Crossplane, IoTronic and the SDI/O mapping |
| 2. Live flow | 2 min | §6 | `Configured`, `dataFresh=true`; Controller A in `LOCAL_PLUS_REMOTE` |
| 3. Revoke and re-enable | 3 min | §9 | A goes to `LOCAL_ONLY`, its light keeps cycling, then a new revision |
| 4. Management outage | 3 min | §10 | the lease expires on A, then the flow recovers |

Describe the access-control results (report §6.1); do not run them live. §§7–8 are optional and need
both Windows operators' agreement, because they have been rehearsed only with reference agents.

---

## 0. Ubuntu startup and health (U, 15 min before)

```bash
systemctl --user is-active sdio-crossbar sdio-coordinator sdio-reconciler
```

Expected: `active` three times.

**Boot race (seen 2026-12-20 23:09, fixed the same night).** Before the fix, a slow Crossbar start
on a cold WSL boot left the coordinator and reconciler `inactive` (`Dependency failed`). They now
start anyway and reconnect by themselves (`docs/report/evidence/recovery/`). If a unit is still not
active after about 2 minutes:

```bash
systemctl --user start sdio-crossbar sdio-coordinator sdio-reconciler
grep -E "coordinator (ready|rejoined)" ~/.local/state/sdio/logs/coordinator.log | tail -1
```

Expected: `coordinator ready (contract sdio-spec-v1)` with the current time. After a Crossbar restart
the line is `coordinator rejoined router; procedures registered again`; the coordinator is not
restarted. If the coordinator instead restarts repeatedly with
`FailClosedError: integrated profile: board evidence source not usable`, Keystone/IoTronic are
not up yet. That's fail-closed by design. Wait until step 1 shows all pods ready.

```bash
scripts/sdio_mgmt.sh status
```

Expected: three units active; listeners `tcp 10.174.114.82:8443`, `tcp 127.0.0.1:8443`,
`unix /run/user/1000/sdio/crossbar.sock`; the IOFlow row.

## 1. Kubernetes verification (U)

```bash
kubectl get nodes
kubectl get pods -n default
kubectl get pods -n crossplane-system
kubectl get pods -n sdio-s4t-provider
kubectl get crd ioflows.sdio.local devices.iot.s4t.crossplane.io providerconfigs.s4t.crossplane.io
```

Expected: node `ellen` `Ready` (v1.37.3+k3s1); all pods `Running 1/1` except the
`keystone-catalog-*` job (`Completed`); three CRDs listed.

## 2. Crossplane and provider verification (U)

```bash
helm list -n crossplane-system
kubectl get providerconfigs.s4t.crossplane.io
kubectl get devices.iot.s4t.crossplane.io
kubectl get device sdio-r09-board-1 \
  -o jsonpath='{.metadata.uid} {.spec.forProvider.uuid} {.spec.deletionPolicy}{"\n"}'
kubectl -n sdio-s4t-provider get deploy provider-s4t -o jsonpath='{.metadata.annotations.sdio\.local/source}{"\n"}{.metadata.annotations.sdio\.local/binary-sha256}{"\n"}'
```

Expected: release `crossplane` chart `crossplane-2.5.0` deployed; `s4t-provider-domain`;
`sdio-r09-board-1  READY True  SYNCED True`; then
`178a76b8-f0e3-4b05-8dac-166e66655869 6ea93a59-c19a-4084-bcf4-c2373d54a6c1 Delete`; then
`github.com/MDSLab/S4T_auto_deploy_4Kubernetes@5653cbc3db5e7075814831a1fff14ffbf090d940+sdio-secret-cache-scope.patch`
and `7a5ced4af229b266dbac2bb03863e6c6d3f8b0117888f14a1c7ac5465bd514b9`, the provider binary
sha256 recorded in `docs/report/evidence/r09/20261220T143316Z/0-pins.txt`.

Point out: the external ID (`spec.forProvider.uuid`) was written by the provider's `Create`
(`POST /v1/boards`), not by us. Ready only means the board *exists* (R09 check 3), so SDI/O
never uses Ready alone.

## 3. Stack4Things / IoTronic verification (U)

```bash
scripts/s4t_api.sh boards | python3 -I -c 'import json,sys
for b in json.load(sys.stdin)["boards"]: print(b["uuid"], b["name"], b["status"], b["type"], b["lr_version"])'
scripts/s4t_api.sh boards/6ea93a59-c19a-4084-bcf4-c2373d54a6c1 sdio-reader | python3 -I -c 'import json,sys; b=json.load(sys.stdin); print(b["uuid"], b["status"])'
```

Expected: exactly one line, `6ea93a59-c19a-4084-bcf4-c2373d54a6c1 sdio-r09-board-1 online virtual 0.4.17`,
then the same UUID `online` as seen by the least-privilege `sdio-reader` identity. Registration
codes are redacted by the script.

## 4. Board-to-resource mapping (U)

```bash
$OP list
$OP status intersection-b sensor-b
$OP --as sdio-reconciler list          # negative: must be refused
```

Expected: one mapping `intersection-b/sensor-b`, `provider_scope s4t`, the managed UID and board ID
above, `"profile": "integrated"`. `status` shows `provisioning_state ready`,
`operational_state online`, `eligible true`, `evidence_remaining_s` between 1 and 10 and
`last_observation_age_s` ≈ 1. The third command fails with `wamp.error.not_authorized`. The
operator role exists only on the local Unix socket.

The joined view (**Device → IoTronic board → resource key → flow**) is this `status` output.
The IoTronic UI is not deployed; see §11.

## 5. Edge startup (A and B)

Before the audience arrives:
1. Both PCs on the hotspot: A `10.174.114.82`, B `10.174.114.56`.
2. **A and B:** `w32tm /resync`, then
   `w32tm /stripchart /computer:time.windows.com /samples:3 /dataonly` (offset well under 1 s).
3. **A:** Broker A, local loop (sensor, controller, light), Agent A. **B:** Broker B, local loop,
   Agent B.
4. **A:** `Get-Content logs\agent-a-live.log -Wait -Tail 5` and
   `Get-Content logs\<run>-traffic_controller.jsonl -Wait | Select-String controller_mode`.
5. **U**, keep on screen:

```bash
kubectl get ioflow -n sdio b-sensor-to-a-remote-1 -w \
  -o custom-columns='PHASE:.status.phase,REV:.status.routeRevision,CONFIGURED:.status.configured,FRESH:.status.dataFresh,REASON:.status.reason'
```

Expected once both agents are registered: `Configured  <rev>  true  true  destination and source ACKed current revision`.
Before that: `Denied ... source domain not live: intersection-b` (seen on 2026-12-20 23:13 with the agents offline).

## 6. The live flow carries the verified identity (U)

```bash
$OP status intersection-b sensor-b | python3 -I -c 'import json,sys; s=json.load(sys.stdin)
print(s["mapping"]["managed_uid"], s["mapping"]["external_board_id"], s["eligible"], [(f["route_revision"], f["decision"], f["data_fresh"]) for f in s["flows"]])'
```

Expected: the managed UID, the board ID, `True`, `[(<rev>, 'configured', True)]`. On A:
`poll ok: 1 assignment(s) [('destination', …)]` and Controller A `LOCAL_PLUS_REMOTE`.

The coordinator stores the admitted tuple on every route row. During the 2026-12-20 two-PC session,
revisions 29–35 were all admitted with exactly this tuple. A's install ACK preceded B's on every
revision. Evidence: `docs/report/evidence/r10-lan/`.

## 7. Infrastructure-driven authorization (U) **(not yet run with the Windows agents)**

Rehearsed with the Ubuntu reference agents (`docs/report/evidence/r10-mapping/20261220T2231Z-mapping`: grants gone ≤ 0.5 s after the remove call, IOFlow reason 1.7 s; correct mapping configured 1.3 s later). Agree with both Windows operators before running it live.

### 7a. Loss of mapping stops grant renewals

```bash
$OP remove intersection-b sensor-b
```

Expected: the IOFlow leaves `Configured` within about 2 s. The reason starts with
`board ineligible: no operator boardMapping for intersection-b/sensor-b`. The next successful poll
withdraws both assignments. A logs the route removal and `ack remove`. Controller A goes to
`LOCAL_ONLY`. Both lights keep cycling.

### 7b. Incorrect mapping is refused

```bash
$OP set intersection-b sensor-b sdio-r09-board-1 --board-id 00000000-0000-0000-0000-000000000000
$OP set intersection-b sensor-b does-not-exist
```

Expected: both refused (`board ID does not match the provider-recorded board for this Device`,
and `device is not on the operator allowlist`). The IOFlow stays non-Configured, and A receives
no assignment.

### 7c. Correct mapping restores federation

```bash
$OP set intersection-b sensor-b sdio-r09-board-1
```

Expected: `eligible true` within about 1–2 s. The IOFlow goes `Pending` and then `Configured`
on a **new** revision (destination offered first, then source). Controller A returns to
`LOCAL_PLUS_REMOTE`.

## 8. Infrastructure failure: virtual board disconnects (U) **(not yet run with the Windows agents)**

```bash
kubectl -n default scale deploy/lightning-rod-r09 --replicas=0
```

Expected: the pod takes about 32 s to exit (it ignores SIGTERM upstream). IoTronic then reports
`offline`. The board turns ineligible about 1 s later. B's source grant is cut at once (local
R10 run: 0.0 s after offline). A falls back within one lease. Watch with
`$OP status intersection-b sensor-b` (`operational_state offline`, `eligible false`).

Recovery:

```bash
kubectl -n default scale deploy/lightning-rod-r09 --replicas=1
```

Expected: board `online` again about 10 s after the scale-up, flow `Configured` about 3 s later on a
new revision.

## 9. Revocation, re-enable and deletion (U)

Revocation and re-enable (measured on two PCs: fallback 1.43 s, first sample 2.61 s):

```bash
kubectl patch ioflow b-sensor-to-a-remote-1 -n sdio --type=merge -p '{"spec":{"enabled":false}}'
kubectl patch ioflow b-sensor-to-a-remote-1 -n sdio --type=merge -p '{"spec":{"enabled":true}}'
```

**Deleting the IOFlow preserves the board** **(not yet run with the Windows agents)**:

```bash
kubectl delete -f kubernetes/examples-ioflow-b-to-a.yaml --wait=true
kubectl get devices.iot.s4t.crossplane.io sdio-r09-board-1
scripts/s4t_api.sh boards/6ea93a59-c19a-4084-bcf4-c2373d54a6c1 sdio-reader | python3 -I -c 'import json,sys; b=json.load(sys.stdin); print(b["uuid"], b["status"])'
kubectl apply -f kubernetes/examples-ioflow-b-to-a.yaml
```

Expected: the delete returns only after the finalizer `sdio.local/route-cleanup` is removed, once
both removal ACKs arrive (host-mode: about 5 s). The Device is still `True True`, and the board
is still `online`. The reconciler's RBAC has no verbs on Devices. Re-applying creates a new IOFlow
UID, which is configured on a new revision.

## 10. Management outage (U), measured twice on two PCs

`--job-mode=ignore-dependencies` guarantees that only the coordinator stops.

```bash
systemctl --user stop --job-mode=ignore-dependencies sdio-coordinator
# about 60 s later
systemctl --user start sdio-coordinator
grep "coordinator ready" ~/.local/state/sdio/logs/coordinator.log | tail -1
```

Expected: `ManagementUnreachable` at once, then A's route expires locally 8.1 s after its last
renewal and Controller A goes `LOCAL_ONLY`. The IOFlow shows `Degraded`, `dataFresh=false`.
The flow returns about 13 s after `coordinator ready` (about 11 s of that is the deliberate
one-lease wait), on a new revision.

### Recording the run (optional)

These scripts perform the same actions and write a timeline to `docs/report/evidence/`:

```bash
env -u PYTHONPATH .venv/bin/python scripts/revocation_evidence.py   # needs the flow Configured
env -u PYTHONPATH .venv/bin/python scripts/reenable_evidence.py     # needs the flow disabled
env -u PYTHONPATH .venv/bin/python scripts/outage_evidence.py --down 60 --watch 45
```

## 11. Management UI

The IoTronic dashboard (`mdslab/iotronic-ui:latest`, Horizon, upstream
`stack4things-improved/yaml_file/iotronic-ui-*.yaml`, ClusterIP port 80) lists boards and their
online status. It cannot show SDI/O mappings, eligibility, evidence age or flow revisions. Those
come from the read-only `sdio_operator.py status` and the IOFlow status, which together cover the
design's operator-view fields. The UI is **not deployed**. If it's wanted for the audience, it
would be one more ClusterIP Deployment reached only through `kubectl port-forward` on
127.0.0.1. That needs approval and isn't required for any step above.

## 12. Troubleshooting

| Symptom | Check | Action |
|---|---|---|
| Crossbar keeps restarting; its log says the LAN address `is no longer assigned` | `ip -4 -br addr show eth1` | rejoin the lab hotspot; the stack recovers by itself (18 s on 2026-12-21). If the lab address really changed: `scripts/sdio_mgmt.sh stop && scripts/sdio_mgmt.sh render && scripts/sdio_mgmt.sh start`, then B updates its hosts entry |
| IOFlow status unchanged for minutes | `systemctl --user is-active sdio-crossbar sdio-coordinator sdio-reconciler` | start any inactive unit (§0) |
| IOFlow shows `ManagementUnreachable` with all units active | `tail -3 ~/.local/state/sdio/logs/coordinator.log` | router restarting: the coordinator and reconciler reconnect within about 5 s of the router being back; agents register again |
| Coordinator restarting, `board evidence source not usable` | `kubectl get pods -n default` | wait for Keystone/IoTronic; fail-closed is intended |
| `eligible false`, `operational_state offline` | `kubectl get pods -n default -l app=lightning-rod-r09` | `kubectl -n default scale deploy/lightning-rod-r09 --replicas=1` |
| Board never comes online after a wagent restart | `kubectl logs -n default deploy/iotronic-wagent \| grep procedure_already_exists` | `kubectl -n default rollout restart deploy/iotronic-wagent` (never `kubectl delete pod`) |
| `Denied: source domain not live` | A/B agent logs show `register ok`? | restart only the affected agent |
| `Denied: destination input not registered` | A registered `upstream-traffic` as `controller-input`? | A restarts Agent A |
| Samples rejected as old or future | clock offsets | `w32tm /resync` on A and B |
| Brief `LOCAL_ONLY` then a new revision | B's Wi-Fi jitter on the WAMP path (report §6.3) | move closer to the hotspot; the fallback is the designed fail-safe |

## 13. Rollback

- Mapping: `$OP set intersection-b sensor-b sdio-r09-board-1` (the identity comes from the Device, so
  this restores the exact tuple above).
- Lightning-Rod or conductor: `kubectl -n default scale deploy/<name> --replicas=1`.
- IOFlow: `kubectl apply -f kubernetes/examples-ioflow-b-to-a.yaml`, then patch `enabled: true` if needed.
- Back to the isolated profile (synthetic runs only, labelled as such):
  `scripts/sdio_mgmt.sh profile isolated && systemctl --user restart sdio-coordinator`. Revert with
  `profile integrated`. Mappings stay stored.
- Never delete the Device `sdio-r09-board-1`: its `deletionPolicy: Delete` would delete the IoTronic board.

## 14. After the demonstration

Stop only the processes you started. If the lab setup is no longer needed, on **A** run
`scripts\windows\a-admin-network.ps1 -Rollback` in an admin shell and remove the 8883 firewall rule.
