# SDI/O federated IoT: presentation and live demo

About 20 minutes: 8 minutes of slides, 12 minutes of live demo. Three presenters: one at each PC and one at the Ubuntu terminal. The full evidence is in [report.md](report.md).

---

## Slides

### Slide 1: Title

**Federated traffic intersections with a software-defined management plane**

- Two intersections on two physical PCs.
- One Ubuntu WSL2 manager.
- Data flows peer to peer; the manager only decides whether a flow may exist.

### Slide 2: The problem

- Intersection A gets better timing if it knows the traffic arriving from B.
- Sharing must be **authorised, revocable and bounded**: no stale or forged data, and no dependence on a central server for local safety.

### Slide 3: Architecture

![System under test](system-diagram.svg)

- **Data path:** Sensor B → Broker B → Agent B → MQTT/TLS 1.3 :8883 → Broker A → Agent A → Controller A.
- **Control path:** the agents register, poll and acknowledge over WAMP/WSS :8443. The manager never sees a sample.

### Slide 4: How a flow is granted

1. An operator creates or enables an IOFlow (a Kubernetes resource).
2. The coordinator offers the **destination** to A first.
3. A installs it and ACKs.
4. Only then is the **source** offered to B; B ACKs and starts forwarding.
5. Every grant is a **lease** of 1–10 s, renewed on each poll. If renewals stop, the agents remove the route themselves.

### Slide 4b: Infrastructure decides eligibility

- **Kubernetes → Crossplane → Stack4Things:** a Crossplane `Device` (`sdio-r09-board-1`) makes the provider create a real IoTronic board. Lightning-Rod connects it over verified TLS.
- **Verified identity:** Device UID `178a76b8…` ↔ IoTronic board `6ea93a59…`. The operator binds it to `intersection-b/sensor-b`.
- **Admission:** a grant needs all of these: Device allowlisted and Ready, the board ID matching what the provider recorded, IoTronic reporting `online`, and evidence less than 10 s old. Ready alone is not enough.
- **Effect:** board offline, IoTronic down or mapping removed → no renewals → A falls back to local-only. Restore → a new revision.

### Slide 5: Safety rules

- Broker A ACL: B's login may write **only** its ingress topic. Forged controller input and light commands are refused.
- Agent A rejects samples more than 5 s old or more than 1 s in the future.
- Controller A falls back to `LOCAL_ONLY` when the remote input is missing for 5 s or the route is removed.
- The local loop (sensor → controller → light) never depends on the manager.

### Slide 6: Results

| Test | Result |
| --- | --- |
| First flow | 470+ samples accepted, 0 rejected |
| Revocation | fallback 1.43 s after disable |
| Reactivation | first sample 2.61 s after enable |
| Sensor fault | fallback 5.01–5.07 s |
| Manager outage (×2) | local expiry 8.1 s; recovery 12.4 s / 13.0 s |
| Peer ACL | every forbidden write refused |
| Automated tests | A 470, B 479, Ubuntu 198 passing |
| Board identity on the live flow | r29–r35 all granted on Device `178a76b8…` ↔ board `6ea93a59…` |
| Provider restart | same board ID, no duplicate (×3) |
| Board offline / mapping removed* | source grant cut 0.0 s / ≤ 0.5 s; new revision on restore |
| IOFlow deleted* | board and Device untouched |

All figures were measured on two PCs over the real LAN, with clocks synchronised, except rows marked *: Ubuntu with reference agents and the real provider, IoTronic and Lightning-Rod.

### Slide 7: What we found

- **A defect we fixed:** during an outage, the IOFlow status kept claiming fresh data. It now shows `Degraded`, `dataFresh=false`.
- **Fail-safe under jitter:** a few seconds of Wi-Fi delay on the control path expires B's lease. The flow stops cleanly and returns on a new revision.
- **Clocks matter:** one PC was 15 s slow, which would have caused every sample to be rejected.

### Slide 8: Limitations and next steps

- Provider failure cases (board offline, mapping removed) are verified on Ubuntu only. With the Windows agents only the positive path is evidenced so far.
- The 10-minute independence run and an outage with WSL2 stopped are not covered.
- A cold WSL boot can leave the coordinator down (boot race; fix after the freeze).
- Next steps:
  - more tolerance for control-path jitter;
  - resuming a still-offered revision;
  - faster recovery after a manager restart;
  - connect and disconnect logging.

---

## Live demo script

Keep both PCs close to the phone hotspot and avoid other traffic on it. Say at the start that a brief fallback to local-only is the designed behaviour, not a failure.

### Before the audience arrives (about 15 minutes)

1. Put both PCs on the hotspot. Check that A is 10.174.114.82 and B is 10.174.114.56.
2. Synchronise both clocks with `w32tm /resync`. Check the offset with `w32tm /stripchart /computer:time.windows.com /samples:3 /dataonly`.
3. Ubuntu: Crossbar, coordinator and reconciler are running, and the IOFlow `b-sensor-to-a-remote-1` is enabled.
4. Start the edge components, with one operator per PC:
   - A: Broker A, the local loop (sensor, controller, light) and Agent A.
   - B: Broker B, its local loop and Agent B.
5. On A, open two windows that follow the logs:
   - `Get-Content logs\agent-a-live.log -Wait -Tail 5`
   - `Get-Content logs\<run>-traffic_controller.jsonl -Wait | Select-String controller_mode`
6. On Ubuntu (WSL terminal, in `~/DS/sdio-federated-iot`), check that all three units are active. If the coordinator or reconciler is `inactive` after a WSL restart, start them (`systemctl --user start sdio-coordinator sdio-reconciler`; boot race, see `demo-runbook.md` §0). Then keep the IOFlow status on screen:

   ```bash
   systemctl --user is-active sdio-crossbar sdio-coordinator sdio-reconciler
   kubectl get ioflow -n sdio b-sensor-to-a-remote-1 -w \
     -o custom-columns='PHASE:.status.phase,REV:.status.routeRevision,CONFIGURED:.status.configured,FRESH:.status.dataFresh,REASON:.status.reason'
   ```

### The demo

1. **Architecture (2 min).** Show slide 3. Data goes straight from B to A; the manager only grants and revokes. The local loops never depend on it.
2. **The flow is live (2 min).**
   - On A, point at `poll ok: 1 assignment(s) [('destination', …)]`, and at the controller in `LOCAL_PLUS_REMOTE` with a longer green time.
   - On Ubuntu, the IOFlow is `Configured` with `dataFresh=true`.
2b. **Infrastructure identity (2 min).** On Ubuntu, show the chain from Kubernetes to IoTronic to the flow (`demo-runbook.md` §§2–4, §6):
   - `kubectl get devices.iot.s4t.crossplane.io` → `sdio-r09-board-1  True  True`;
   - `scripts/s4t_api.sh boards` → the same board ID, `online`;
   - `sdio_operator.py status intersection-b sensor-b` → `eligible true`, the flow `configured`.

   Optional, only if both Windows operators agree beforehand (rehearsed only with reference agents): remove the mapping and restore it (`demo-runbook.md` §7). A falls back, then recovers on a new revision.
3. **Security (1 min).** Describe the peer ACL test: B's login can write only its ingress topic, and forged controller input and light commands were refused. Don't run it live.
4. **Revoke (2 min).**
   - Ubuntu disables the IOFlow:

     ```bash
     kubectl patch ioflow b-sensor-to-a-remote-1 -n sdio --type=merge -p '{"spec":{"enabled":false}}'
     ```

   - Within about 2 s the IOFlow shows Pending "disabled".
   - Within about 1.5 s, A logs the route removal and `ack remove`, and the controller switches to `LOCAL_ONLY`.
   - A's light keeps cycling.
5. **Re-enable (1 min).** Ubuntu enables the IOFlow again:

   ```bash
   kubectl patch ioflow b-sensor-to-a-remote-1 -n sdio --type=merge -p '{"spec":{"enabled":true}}'
   ```

   The IOFlow is Configured on the next revision in about 4.4 s. A new revision is issued: A's install ACK comes first, then B's, and Controller A is in `LOCAL_PLUS_REMOTE` within about 3 s.
6. **Management outage (3 min).**
   - Ubuntu stops only the coordinator. The `--job-mode=ignore-dependencies` option is required, because a plain stop would also stop the reconciler, which depends on it:

     ```bash
     systemctl --user stop --job-mode=ignore-dependencies sdio-coordinator
     ```

   - The IOFlow shows `ManagementUnreachable` at once.
   - A logs `no_such_procedure` but keeps its route until the lease ends, about 8 s, then falls back.
   - The IOFlow turns `Degraded` with `dataFresh=false`.
   - Start the coordinator again, and show when it was ready:

     ```bash
     systemctl --user start sdio-coordinator
     grep "coordinator ready" ~/.local/state/sdio/logs/coordinator.log | tail -1
     ```

   - After it is ready, the coordinator first waits one maximum lease for safety. Both agents re-register, and the flow is back about 13 s later on a fresh revision.
7. **Close (1 min).** Show slides 6 and 7.

### Recording numbers during the demo (optional)

Ubuntu's timed scripts do the same actions and also write the timeline to `docs/report/evidence/`. Use them only if the demo run should be recorded:

```bash
env -u PYTHONPATH .venv/bin/python scripts/revocation_evidence.py   # needs the flow Configured
env -u PYTHONPATH .venv/bin/python scripts/reenable_evidence.py     # needs the flow disabled
env -u PYTHONPATH .venv/bin/python scripts/outage_evidence.py --down 60 --watch 45
```

### If something goes wrong

- **The flow does not come back:** check that both agents logged `register ok`, then restart only the affected agent.
- **Samples rejected as too old or from the future:** a clock has drifted; resynchronise it.
- **B's link keeps dropping:** move the PCs nearer the phone. The fallbacks themselves demonstrate the fail-safe design.

### Afterwards

Stop only the processes you started. If the lab setup is no longer needed:
- roll back A's network changes by running `scripts\windows\a-admin-network.ps1 -Rollback` in an admin shell;
- remove the 8883 firewall rule.
