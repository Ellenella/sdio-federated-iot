# SDI/O federated IoT: integration test report

2026-12-20

## Summary

Two simulated traffic intersections on two physical Windows PCs exchange live sensor data directly over mutually authenticated MQTT/TLS. An Ubuntu WSL2 management plane decides **whether** that flow may exist; it never carries the data itself.

Every planned two-PC test passed:
- the flow starts only after both sides acknowledge it;
- revocation and loss of management cut it off within a bounded time;
- each intersection's local traffic loop kept running through every fault.

Key results:

- **First flow:** 470+ samples accepted on Windows A, 0 rejected; Controller A switched to `LOCAL_PLUS_REMOTE`.
- **Revocation:** last remote sample 1.16 s and local fallback 1.43 s after the IOFlow was disabled.
- **Reactivation:** first sample on the new revision 2.61 s after re-enabling.
- **Sensor fault:** Controller A fell back 5.07 s and 5.01 s after the last sample (the 5 s timeout plus one evaluation step).
- **Management outage (run twice):**
  - A's route expired locally 8.1 s after its last renewal, and the controller fell back.
  - The flow recovered on a fresh revision 12.4 s and 13.0 s after the coordinator returned.
- **Security:** Broker A refused every peer write outside B's ingress topic (forged controller input, light commands, a third intersection's prefix).
- **Tests:** 470 automated tests pass on Windows A and 479 on Windows B.

All timings are N-level evidence: two PCs on the real hotspot LAN. They come from each machine's own logs. Clocks were synchronised to within 0.06 s on A and about 0.55 s on B.

## System under test

![System under test: data path and control path](system-diagram.svg)

**Data path:**
1. Sensor B publishes to its local broker.
2. Agent B forwards only while it holds a valid source lease. It sends over mutually authenticated MQTT/TLS straight to Broker A.
3. Agent A accepts only fresh samples for its installed destination route. It maps them to a stable input.
4. Controller A reads that input alongside its own local sensor.

**Control path:**
- The agents reach the Ubuntu manager over WAMP/WSS. They register, poll for assignments every second and acknowledge them.
- The manager offers the destination first, and the source only after the destination's install ACK.
- The manager never sees a traffic sample.

Every grant is a lease that the agents enforce themselves. So if the manager is lost, the flow ends within one lease, and both local loops keep running.

## Method

### Evidence levels

Each result is labelled by where it was observed:

| Level | Where observed |
| --- | --- |
| **U** | unit tests |
| **L** | loopback on one PC |
| **N** | two physical PCs on the real LAN |
| **I** | with the Crossplane/Stack4Things provider integrated |

Only N and I count toward the acceptance experiments E1–E4 and requirements R01–R10. Every timing in this report is N-level.

### Environment

| Role | Machine | Address |
| --- | --- | --- |
| Intersection A (destination): Broker A, Agent A, Sensor/Controller/Light A | PC A, Windows 11 | 10.174.114.82 |
| Intersection B (source): Broker B, Agent B, Sensor/Controller/Light B | PC B, Windows 11 | 10.174.114.56 |
| Management: Crossbar (WAMP over WSS 8443), coordinator, IOFlow reconciler, K3s v1.37.3 | Ubuntu WSL2 on PC A | `sdio-mgmt.lab:8443` |

- Both PCs joined one phone hotspot.
- Each PC runs Mosquitto 2.1.4.
- Broker A's peer listener on 8883 uses TLS 1.3 with a private peer CA. Only the `peer-b` login may connect.
- The WSL VM accepts inbound traffic on 8443 from PC B only.

### Clocks

- Both PCs were synchronised to time.windows.com before testing.
- A's offset was ±0.06 s. Before the fix, A's clock had been 15.3 s slow.
- B's offset was about +0.55 s. B converted its times to A's clock.
- A's input mapper rejects samples more than 5 s old or more than 1 s in the future. No sample was rejected in the whole session.

### How times were taken

Each event's time comes from the log of the machine where it happened:

- Agent A's log and JSON events;
- Controller A's JSONL log, which records the boot ID and sequence number of every remote sample it uses;
- Broker A's verbose log;
- Agent B's log;
- the Ubuntu coordinator's log, plus a read-only IOFlow status recorder (about 0.2 s resolution).

Ubuntu's raw evidence for the outage tests is in `docs/report/evidence/outage/`.

### Contract

The agents speak the specification's §8 WAMP procedures (`sdio.domain.{a|b}.register/poll/ack/…`). The three workstreams agreed amendments A1–A8 during integration:

- ticket login;
- one install ACK per revision;
- removal by absence from a successful poll;
- leases of 1–10 s;
- topics and endpoints filled in by the coordinator;
- strict rejection of unknown fields.

## Results

All times are UTC on 2026-12-20, on Windows A's clock.

| Test | Requirement | Result | Key figure |
| --- | --- | --- | --- |
| Automated tests | — | Pass | A: 470 passed, 1 skipped (POSIX-only); B: 479 passed |
| Broker A local ACLs (16 cases, checked by delivery) | R06 | Pass | 16/16 |
| Management reachability probes | R03 | Pass | A 18/18, B 18/18; from B only 8443 open (6443, 10250, 80 closed) |
| Peer ACL, B to A over TLS 1.3 | R06 | Pass | ingress write accepted; forged controller input, light command and `intersection-c` prefix refused (rc 135); B read 0 messages |
| First flow (revision 29) | R04, R05 | Pass | 470+ accepted, 0 rejected; `LOCAL_PLUS_REMOTE` |
| Revocation | R07 | Pass | fallback 1.43 s after disable |
| Reactivation (revision 30) | R07 | Pass | first sample 2.61 s after enable |
| Sensor B fault | R08 | Pass, at the boundary | fallback 5.07 s and 5.01 s |
| Management outage, run 1 | R08 | Pass | local expiry 8.1 s; recovery 12.4 s |
| Management outage, run 2 (after status fix) | R08 | Pass | local expiry 8.1 s; recovery 13.0 s |

### First flow

The coordinator offered the destination first. It granted the source only after A's install ACK, as the specification requires.

| Event (A) | Time |
| --- | --- |
| Destination assignment received | 18:37:21.784 |
| Install ACK sent | 18:37:21.838 |
| First remote sample accepted | 18:37:22.506 |

### Revocation and reactivation

| Event | Revocation (disable 18:47:07.320) | Reactivation (enable 18:53:42.888) |
| --- | --- | --- |
| Route change seen in a poll | removed +1.34 s, UNSUBSCRIBE | installed +1.81 s (new revision 30) |
| ACK | remove +1.37 s | install +1.82 s |
| Last / first remote sample | last +1.16 s | first +2.61 s |
| Controller A | `LOCAL_ONLY` +1.43 s | `LOCAL_PLUS_REMOTE` +2.69 s |

After revocation, a later sample from B still reached Broker A but was delivered to no subscriber. B's timeline agrees with A's to within about 0.05 s.

### Sensor B fault

| Event (A) | Stop 1 | Stop 2 |
| --- | --- | --- |
| Last accepted sample | 18:56:21.462 | 18:57:08.253 |
| Controller A to `LOCAL_ONLY` | 18:56:26.532 (+5.07 s) | 18:57:13.263 (+5.01 s) |
| First sample after restart | 18:56:50.342 | 18:57:30.821 |
| Controller A to `LOCAL_PLUS_REMOTE` | +0.04 s after that sample | +0.07 s |

- The route stayed installed on revision 30 throughout, and the management plane did not react, as intended.
- Each restarted sensor (new boot ID, sequence 0) was accepted without a single rejection. So a restart is not mistaken for a replay.
- Restart-to-first-sample latency was **not measured**. Two operators on PC B restarted the sensor at the same time. Controller A's log confirms this: four separate boot IDs in the window, never interleaved.

### Management outage

Only the coordinator was stopped, for about 60 s. Crossbar, the reconciler, K3s, Stack4Things and WSL kept running.

| Event | Run 1 | Run 2 |
| --- | --- | --- |
| Coordinator stopped | 19:11:34.454 | 19:23:32.237 |
| A's last successful poll (lease 8 s) | 19:11:34.162 | 19:23:32.194 |
| A's polls during the outage | 61 × `wamp.error.no_such_procedure`, deadlines kept | same |
| Last accepted sample (B's shorter lease ended first) | 19:11:39.408 | 19:23:35.392 |
| A's destination expired locally | 19:11:42.266 (8.1 s after last poll start) | 19:23:40.312 (8.1 s) |
| Controller A to `LOCAL_ONLY` | 19:11:42.309 | 19:23:40.357 |
| Coordinator ready | 19:12:37.034 | 19:24:34.466 |
| A re-registered after `sdio.error.stale_session` | 19:12:38.119 | 19:24:36.047 |
| New revision installed and ACKed by A | r31, 19:12:48.314 | r34, 19:24:46.252 |
| First sample on the new revision | 19:12:49.382 | 19:24:47.372 |
| Controller A to `LOCAL_PLUS_REMOTE` (time after ready) | 19:12:49.429 (12.4 s) | 19:24:47.469 (13.0 s) |
| IOFlow status during the outage | stayed `Configured`, `dataFresh=true` (defect) | `ManagementUnreachable` +1.6 s, `Degraded`, `dataFresh=false` +13.8 s |

- Both expiries fell inside the coordinator's recorded upper bound.
- A's light kept cycling through both outages.
- About 11 s of each recovery is the coordinator's deliberate wait of one maximum lease after a restart.

## Findings and defects

1. **The IOFlow status was false during a management outage (fixed).**
   - In outage run 1, the IOFlow stayed `Configured`, `dataFresh=true` for 60 s, although every grant had expired. The reconciler skipped its pass and left the last status in place.
   - This broke the specification's rule "do not fabricate endpoint state". Routing was never at risk, because leases expire on the agents.
   - Ubuntu fixed the reconciler in commit `a82a66b`. It now sets `ManagementUnreachable` on the first failed sync, and `Degraded` with `dataFresh=false` after the longest lease. Run 2 confirmed the fix.
2. **A few seconds of delay on the management path can interrupt the flow.**
   - Twice between the outage runs, B's polls got no reply within 2 s, for about 5 s. Ubuntu's logs show that once the replies reached B late, and once a request arrived too late.
   - B kept forwarding until its 4–6 s source lease ran out. Then it stopped forwarding and ACKed `remove`, as specified.
   - The coordinator retired the flow. Controller A fell back for 3.9 s and 6.2 s, and a new revision restored the flow.
   - Broker A's log shows B's MQTT data arriving every second without a gap until B closed the link cleanly. So the data path was healthy; the stall was on B's WAMP path over the hotspot to WSL.
   - The behaviour is fail-safe and bounded, but sensitive to Wi-Fi jitter.
3. **Fallback after a silent sensor lands at the 5 s boundary.** The controller checks its 5 s remote timeout at its next decision, so fallback came 5.01–5.07 s after the last sample. The team deliberately kept the 5 s setting and reports it as 5 s plus one evaluation step.
4. **Recovery after a coordinator restart includes a deliberate 10 s wait.** After a restart, the coordinator ignores the expiry times it stored and waits one maximum lease, in case WSL rebooted. If it trusted the stored times when the machine has not rebooted, recovery would drop from about 13 s to about 3 s.
5. **Clock skew would have rejected valid data.** Windows A's clock was 15.3 s slow before testing, far beyond the 5 s freshness window. Synchronising both PCs was a precondition for every test.
6. **Two Windows problems with Mosquitto credentials:**
   - On PC A, `mosquitto_passwd.exe` 2.1.4 set an ACL for the principal `Ellen\`, because the user name equals the computer name. This locked the password file after the first user was added. A small Python writer for Mosquitto's `$7$` hash format replaced it, and was verified against a real broker.
   - `icacls` with a bare user name resolved to the machine principal too, so the setup script grants access by SID.
7. **Concurrent operators corrupt measurements.** In the sensor fault test, two agent sessions on PC B restarted Sensor B at the same time. Controller A's log of the boot ID for each sample made this detectable afterwards.

## Limitations and future work

### Not covered by this report

- **Provider integration (I-level, R09–R10).** The Crossplane and Stack4Things provider was being deployed on Ubuntu during this work. Its board-admission evidence is outside these tests.
- **E1 local-independence run.** The planned 10-minute run of both intersections with management stopped was not done. The two 60 s outage runs show the same behaviour over a shorter span.
- **Sensor restart latency.** Not measured, because of the concurrent operators (finding 7).
- **Test count difference.** A runs 470 tests and B 479 on the same code base. The difference was not investigated.
- **Model scope.** Each intersection is one simulated approach with synthetic traffic counts, not a conflict-safe physical controller.

### Future work (after the code freeze)

- **Tolerate management jitter:**
  - a longer poll timeout or more lease headroom on B;
  - let an agent resume a revision the coordinator still offers, instead of forcing a new one.
- **Faster recovery:** after a coordinator restart, trust the stored grant expiries when the host has not rebooted. Recovery would take about 3 s instead of 13 s.
- **Better logging:**
  - log MQTT connect and disconnect events on both agents;
  - add a `lease_expired` line to Agent A's own log. Today the expiry is visible only through Controller A's `route_removed reason=Expired`.
- **Optional:** lower the controller's remote timeout so fallback lands strictly under 5 s.

## AI disclosure

An AI assistant (Claude) was used.
