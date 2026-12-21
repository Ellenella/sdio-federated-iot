# SDI/O Based Federated IoT Resource Orchestration Using Kubernetes, Crossplane and Stack4Things: A Smart Traffic Management Case Study

**Date:** 21 December 2026 </br>
**Course** : Distributed system </br> 
**Done by** : by Heaven and Ellen </br>
**Advisor** : Giuseppe Tricomi </br>

## Abstract

Autonomous IoT domains need to share live sensor data without giving up local control or depending on a central data relay. This report presents a prototype that manages such sharing declaratively, combining software-defined I/O (SDI/O) with Kubernetes, Crossplane and Stack4Things. A sensor flow between domains is declared as a Kubernetes resource and granted through short leases. It is authorized only while the infrastructure board bound to the source is verified as online; the data itself travels directly between domains over MQTT. The case study is a pair of simulated traffic intersections.

The system was deployed across two physical Windows PCs and an Ubuntu management environment hosted in WSL2 on one of them. Live B-to-A federation, revocation, reactivation, sensor failure and coordinator outage were validated on this deployment, with the flow authorized through a Crossplane-managed Stack4Things virtual board. Board disconnection, mapping changes and IOFlow deletion were validated separately on Ubuntu using reference agents in place of the Windows agents.

In the two-PC session, the destination accepted all 4,026 samples that its broker received from the source. The destination returned to local-only control 1.43 s after revocation and about 8 s after loss of the coordinator, while its local control loop kept running. The results show that infrastructure and I/O lifecycles can be joined in one declarative workflow. A ten-minute management outage and infrastructure failures with the Windows agents remain to be tested.

**Keywords:** Internet of Things, software defined I/O, federation, Kubernetes, Crossplane, Stack4Things, MQTT, WAMP, leases

## 1. Introduction

### 1.1 Problem

A traffic intersection can choose better signal timings if it knows how much traffic is arriving from its neighbour. The two intersections may belong to different administrative domains, however. Each must keep operating alone, decide what it shares, and be able to withdraw access. A central relay would simplify sharing but would put every sample, and every failure, in one place.

Two lifecycles are involved. The *infrastructure* lifecycle covers the devices: registration, connection and removal. The *I/O* lifecycle covers the data flows between them: authorization, activation and revocation. If they are managed separately, a flow can outlive the device that justified it.

### 1.2 Objective and research questions

The objective is to integrate SDI/O, Kubernetes, Crossplane and Stack4Things into one declarative and manageable IoT infrastructure. Smart traffic management is the proof of concept; optimizing traffic is not a goal. Three questions guide the work:

- **RQ1. Federation:** Can a cross-domain sensor flow be declared, activated and revoked at runtime while its data travels directly between the domains?
- **RQ2. Integration:** Can the verified state of a managed infrastructure resource control whether that flow is authorized?
- **RQ3. Resilience:** Does each domain keep operating, with bounded use of remote data, when a sensor or the management plane fails?

### 1.3 Contributions

1. A working two-domain prototype with central control and direct data exchange.
2. An admission mechanism that binds a Crossplane-managed Stack4Things board to an SDI/O resource and re-checks it for as long as the flow is active.
3. An evaluation on two physical PCs, supported by integration tests on Ubuntu, with the recorded evidence and the open gaps stated.

## 2. Background and related work

**Stack4Things** extends cloud infrastructure management to IoT nodes, offering sensing and actuation as a service [1]. Its IoTronic service keeps the board inventory, and the Lightning-Rod agent connects each board to it.

**Kubernetes and Crossplane.** Kubernetes custom resources add new declarative types to its API [2]. Crossplane uses them to manage external infrastructure through providers [3]. D'Agati et al. integrate Stack4Things with Kubernetes, both directly and through a Crossplane provider, so that IoT nodes become Kubernetes objects [4]. This project reuses the provider published by the MDSLab group [5] and adds a layer above it: the state of the managed board decides whether a cross-domain data flow is permitted.

**SDI/O** is used here in the sense of the project's reference architecture: a controller decides which inputs and outputs are connected, and separate forwarders carry the data. The domain agents approximate the architecture's I/O router. No programmable network switching is implemented.

**Protocols.** MQTT 5.0 [6] carries sensor data. WAMP [7] carries routed remote procedure calls between the agents and the coordinator.

**Leases** grant a right for a limited time, so it lapses without further communication if the grantor or holder fails [8]. The prototype applies this idea to data flows.

No systematic literature review was carried out, so this report makes no claim of novelty.

## 3. System design

### 3.1 Architecture

![System architecture: direct data path and separate control path](system-diagram.svg)

*Figure 1. Data moves directly from intersection B to intersection A; the management plane only grants and revokes.*

| Plane | Path |
| --- | --- |
| Data | Sensor B → Broker B → Agent B → MQTT/TLS 1.3 → Broker A → Agent A → Controller A |
| Control | Agents ↔ Crossbar (WAMP over TLS) ↔ coordinator ↔ reconciler ↔ Kubernetes |
| Infrastructure | Crossplane `Device` → Stack4Things provider → IoTronic board ← Lightning-Rod |

*Table 1. The three planes.*

Each intersection has its own broker, sensor, controller and light. Controller A has two modes: `LOCAL_ONLY`, and `LOCAL_PLUS_REMOTE` when valid data from B is available.

### 3.2 Flow lifecycle

An operator declares a flow as an `IOFlow` custom resource. The reconciler passes it to the coordinator, which grants it in a fixed order:

1. The destination route is offered to Agent A, which installs and acknowledges it.
2. Only then is the source route offered to Agent B, which acknowledges it and starts forwarding.
3. Each grant is a lease of 1–10 s, renewed when the agent polls, normally every second.
4. If the flow is disabled, the route disappears from the next poll and the agent removes it. If polling fails, the lease expires on the agent itself.

Every new activation gets a new revision number, so messages from an earlier grant cannot be mistaken for current ones.

### 3.3 Joining the infrastructure and I/O lifecycles

An operator maps the resource `intersection-b/sensor-b` to a Crossplane `Device`. The coordinator then grants the flow only if all of these hold:

- the `Device` is on the operator's allowlist and is Ready;
- the mapped board ID equals the one the provider recorded on the `Device`;
- IoTronic reports the board as online, with a live session;
- that evidence is less than 10 s old.

`Ready` alone is not sufficient, because it shows only that the board exists. Leases are also limited by the remaining lifetime of the evidence, so a flow cannot long outlive proof of its board.

### 3.4 Security and local autonomy

- Agents authenticate to the coordinator with tickets over verified TLS, and may call only their own domain's procedures.
- Intersection B's login on Broker A may write only to its own ingress topic.
- Agent A rejects samples more than 5 s old or more than 1 s in the future.
- Controller A returns to `LOCAL_ONLY` when its route is removed or no remote sample arrives for 5 s.
- The local loop has no dependency on the management plane.

## 4. Implementation

| Role | Location | Main components |
| --- | --- | --- |
| Intersection A (destination) | PC A, Windows 11 | Mosquitto 2.1.4, Agent A, sensor, controller, light |
| Intersection B (source) | PC B, Windows 11 | Mosquitto 2.1.4, Agent B, sensor, controller, light |
| SDI/O management | Ubuntu WSL2 on PC A | Crossbar, coordinator with SQLite, IOFlow reconciler |
| Infrastructure management | K3s v1.37.3 on the same Ubuntu | Crossplane 2.5.0, Stack4Things provider, Keystone, IoTronic, Lightning-Rod 0.4.17 |

*Table 2. Deployment. Ubuntu is a logical environment on PC A, not a third machine.*

- **Edge and coordinator** are written in Python. Both PCs run the same edge code with different configuration.
- **Provider:** built from a pinned upstream commit [5] with one local patch that limits its Secret access to a single namespace.
- **Exposure:** the Stack4Things services are reachable only inside the cluster. The WSL environment accepts inbound connections from PC B only on the coordinator port.
- **Contract:** the agents and coordinator share a versioned message contract that rejects unknown fields.

## 5. Evaluation method

### 5.1 Test environments

| Label | Environment | Used for |
| --- | --- | --- |
| **Two PC** | Both Windows PCs on one hotspot LAN, real agents, board verification active | Flow activation, revocation, sensor failure, coordinator outage |
| **Ubuntu** | Real Crossplane, provider, IoTronic and Lightning-Rod, with reference agents and no MQTT data | Board lifecycle, mapping changes, board failure, flow deletion, router recovery |
| **Automated** | Unit and loopback tests | Regression only; not counted as experimental evidence |

*Table 3. Test environments. Every result below carries one of these labels.*

### 5.2 Measurement

Event times come from the log of the machine where the event occurred. PC A's clock was within 0.06 s of the reference and PC B's within about 0.6 s. Intervals reported for Controller A use timestamps taken on PC A, including its WSL environment. Traffic counts are simulated.

Appendix B lists the evidence. Windows A's raw logs and Ubuntu's records are included with checksums, and a script recomputes the main Windows A figures.

## 6. Results

All two-PC tests took place on 20 December 2026; times are in UTC.

### 6.1 Federation and revocation (RQ1)

| Measure | Result |
| --- | --- |
| Samples received by Broker A from intersection B | 4,026 |
| Samples accepted / rejected by Agent A | 4,026 / 0 |
| Flow revisions activated | 7 (revisions 29–35) |
| Revocation: last remote sample after disabling | 1.16 s |
| Revocation: Controller A in `LOCAL_ONLY` | 1.43 s |
| Reactivation: first remote sample after enabling | 2.61 s |
| Reactivation: Controller A in `LOCAL_PLUS_REMOTE` | 2.69 s |

*Table 4. Live federation (two-PC).*

Broker A's log shows the samples arriving over connections from PC B's own address, which confirms the direct path. On every revision, A's acknowledgement preceded B's.

The controller made use of the remote input: it commanded green times of 13–18 s with remote data and 10–12 s without. This confirms that the input took effect; it does not measure any traffic benefit.

**Access control.** Broker A refused all six forbidden writes attempted with B's credentials: forged controller inputs, light commands, and data under a third intersection's prefix. All 16 local access checks passed, and the 18 management-permission checks passed on each PC.

### 6.2 Infrastructure management and integration (RQ2)

| Test | Environment | Result |
| --- | --- | --- |
| Create a board through Crossplane and connect Lightning-Rod | Ubuntu | Board online; same ID in the `Device` and in IoTronic |
| Restart the provider | Ubuntu | Same ID, no duplicate board |
| Update a board and revert it | Ubuntu | Visible in IoTronic after 2.8 s and 5.9 s |
| Delete a disposable board | Ubuntu | Removed from both systems; main board unaffected |
| Authorize the live flow with the verified board | **Two-PC** | All 14 route records (revisions 29–35, both roles) carry the same verified identity |
| Unlisted device or wrong board ID | Ubuntu | Refused; no grant issued |
| Board goes offline | Ubuntu | Source grant withdrawn as soon as the board was reported offline |
| IoTronic unavailable | Ubuntu | Board ineligible after 7.8 s, within the 10 s evidence limit |
| Remove the mapping from an active flow | Ubuntu | Both grants withdrawn within 0.5 s |
| Restore the board / the mapping | Ubuntu | Flow configured again after 2.5 s / 1.3 s, on a new revision |
| Delete the `IOFlow` | Ubuntu | Flow removed; board and `Device` unchanged |

*Table 5. Infrastructure lifecycle and its effect on the flow.*

The provider kept the `Device` Ready while its board was offline. This confirms the need to check IoTronic directly. Stopping Lightning-Rod took about 32 s because its container shut down slowly; that delay precedes the detection times above.

### 6.3 Failure behaviour (RQ3)

| Event | Sensor B stopped (two runs) | Coordinator stopped for about 60 s (two runs) |
| --- | --- | --- |
| Controller A in `LOCAL_ONLY` | 5.07 s and 5.01 s after the last sample | 7.9 s and 8.1 s after the stop |
| Cause | 5 s remote-data timeout | Lease expired locally on Agent A |
| Flow restored | Within 0.07 s of the first new sample, same revision | 12.4 s and 13.0 s after the coordinator was ready, new revision |

*Table 6. Failure and recovery (two-PC).*

**Local operation.** During the 76-minute controller run, Sensor A produced 4,553 samples with no gap above 1.2 s, and Light A made only valid phase changes. It completed nine changes in each outage window.

**Interruptions from network delay.** Controller A also fell back three times without an injected fault, for 3.9 s, 6.2 s and 2.1 s. In the first two cases, B's polls went unanswered for a few seconds, so its lease expired. Broker A continued to receive samples until B closed the connection, so the data path itself was healthy. The third case was not investigated.

**Management-plane recovery (Ubuntu).** After Crossbar was restarted, killed, or stopped for 20 s, the services reconnected and the flow returned on a new revision. In a cold boot while PC A was on another network, Crossbar could not start; the management plane became ready 18 s after the expected address returned, without manual action.

### 6.4 Automated tests

| Suite | Result |
| --- | --- |
| Ubuntu management plane | 204 passed |
| Edge code on Windows A | 470 passed, 1 skipped |
| Edge code on Windows B | 467 passed, 1 skipped in B's own report; an earlier version of this report gave 479 |

*Table 7. Regression tests. The difference between the two Windows B counts has not been resolved.*

## 7. Discussion

### 7.1 Answers to the research questions

**RQ1.** Yes, for one flow in one direction. It was declared, activated and revoked through Kubernetes without restarting the controller, and its data did not pass through the management plane.

**RQ2.** Yes for authorization on the two-PC deployment, where every grant relied on the verified board. The effect of losing that board is confirmed only with reference agents.

**RQ3.** Yes for the faults tested. Remote data stopped being used within a bounded time, and local control continued.

| Research objective | Status | Remaining gap |
| --- | --- | --- |
| Distributed IoT architecture | Demonstrated | – |
| SDI/O-based resource federation | Demonstrated | Discovery results and one-shot reads not run between the PCs |
| Kubernetes declarative management | Demonstrated | Flow deletion not run with the Windows agents |
| Direct cross-domain communication | Demonstrated | – |
| Dynamic authorization and revocation | Demonstrated | – |
| Local autonomy | Partially demonstrated | Ten-minute run without management |
| Fault tolerance | Demonstrated for sensor and coordinator failure | Full WSL2 outage with both PCs running |
| Crossplane infrastructure management | Demonstrated on Ubuntu | – |
| Stack4Things resource management | Demonstrated on Ubuntu | Virtual board only |
| Integration of infrastructure and I/O lifecycles | Partially demonstrated | Infrastructure failures with the Windows agents |

*Table 8. Assessment of the research objectives.*

### 7.2 Design trade-offs

- **Lease length.** Short leases limit how long an unmanaged flow survives but make it sensitive to network delay. The unplanned fallbacks show this cost.
- **Recovery delay.** About 11 s of each coordinator recovery is a deliberate wait for older leases to expire. Trusting stored expiry times when the host has not rebooted could reduce this.
- **Fallback limit.** Fallback after sensor silence slightly exceeds 5 s because the controller applies the timeout at its next decision.

### 7.3 Lessons learned

- **Status must reflect uncertainty.** In the first outage, the `IOFlow` still reported fresh data although every grant had expired. It now reports `ManagementUnreachable` and then `Degraded`; the second outage confirmed the correction.
- **Service dependencies need testing at boot.** A slow Crossbar start once left the coordinator and reconciler stopped. They now start independently and reconnect.
- **Clock synchronization is a precondition.** PC A's clock was initially 15.3 s slow, enough for valid samples to be rejected.
- **Fixed addresses are fragile.** A change of network stops the coordinator endpoint until the address is restored or reconfigured.

## 8. Limitations and threats to validity

- **Scale:** one flow, one direction, two domains and a single-node cluster. Throughput and scalability were not evaluated.
- **Few repetitions:** each fault was run once or twice, so the timings are observations, not statistical estimates.
- **Virtual board:** Lightning-Rod runs on PC A and represents B's device. It does not prove the physical origin of B's samples.
- **Shared host:** the management environment and intersection A share PC A, so their failures are not fully independent.
- **Simulated workload:** traffic counts are synthetic and the controller is not a certified traffic controller.
- **Test interference:** two operators restarted Sensor B at the same time in the sensor test, so restart latency was not measured.
- **Evidence coverage:** Windows B's raw logs are not in the repository; its results come from its own report and from the other machines' logs.
- **Upstream access control:** the IoTronic version used lets any project read a board by its ID, so SDI/O does not rely on it for authorization.

## 9. Conclusion and future work

The prototype joins infrastructure management and data-flow management in one declarative workflow. Kubernetes holds the desired flow, Crossplane and Stack4Things manage and report on the board, and the SDI/O coordinator turns both into short-lived grants. Data then moves directly between the domains, and each domain can continue alone.

Future work, in order of priority:

1. Repeat the board-failure, mapping and flow-deletion tests with the Windows agents.
2. Run the ten-minute local-independence test and a full WSL2 outage.
3. Improve tolerance to control-path delay, including resuming a revision that is still offered.
4. Shorten coordinator recovery, and log lease expiry and broker connections on the agents.
5. Evaluate physical boards, more domains and more flows.

## AI disclosure

An AI assistant (Claude) was used.

## References

[1] F. Longo, D. Bruneo, S. Distefano, G. Merlino, and A. Puliafito, "Stack4Things: a sensing-and-actuation-as-a-service framework for IoT and cloud integration," *Annals of Telecommunications*, vol. 72, pp. 53–70, 2017, doi: [10.1007/s12243-016-0528-5](https://doi.org/10.1007/s12243-016-0528-5).

[2] Kubernetes, "Extend the Kubernetes API with CustomResourceDefinitions." [Online]. Available: <https://kubernetes.io/docs/tasks/extend-kubernetes/custom-resources/custom-resource-definitions/>

[3] Crossplane, "Crossplane documentation, v2.5." [Online]. Available: <https://docs.crossplane.io/v2.5/>

[4] L. D'Agati, G. Tricomi, M. Arena, F. Longo, A. Puliafito, and G. Merlino, "IoT Orchestration in the Compute Continuum: Integrating Kubernetes with Stack4Things," in *2025 IEEE 25th International Symposium on Cluster, Cloud and Internet Computing Workshops (CCGridW)*, Tromsø, Norway, 2025, pp. 140–147, doi: [10.1109/CCGridW65158.2025.00028](https://doi.org/10.1109/CCGridW65158.2025.00028).

[5] MDSLab, "S4T_auto_deploy_4Kubernetes," commit 5653cbc. [Online]. Available: <https://github.com/MDSLab/S4T_auto_deploy_4Kubernetes/tree/5653cbc3db5e7075814831a1fff14ffbf090d940>

[6] A. Banks, E. Briggs, K. Borgendale, and R. Gupta, Eds., "MQTT Version 5.0," OASIS Standard, Mar. 7, 2019. [Online]. Available: <https://docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html>

[7] WAMP, "Protocol Specification – WAMP version 2." [Online]. Available: <https://wamp-proto.org/spec.html>

[8] C. Gray and D. Cheriton, "Leases: an efficient fault-tolerant mechanism for distributed file cache consistency," in *Proc. 12th ACM Symposium on Operating Systems Principles*, 1989, pp. 202–210, doi: [10.1145/74850.74870](https://doi.org/10.1145/74850.74870).

## Appendix A. Requirement status

| Requirement | Highest environment tested | Status | detail status
| --- | --- | --- | --- |
| R01 Local independence | Two-PC (60 s outages) | Partially verified | Ten-minute test remaining |
| R02 Discovery by capability | Automated; permission check from both PCs | Partially verified | Full two-PC result verification remaining | 
| R03 One-shot remote read | Automated | Partially verified | Two-PC experiment remaining |
| R04 Declarative binding | Two-PC | Verified | completed |
| R05 Direct B-to-A data | Two-PC | Verified | completed |
| R06 Sharing permissions | Two-PC | Verified | completed |
| R07 Disable or delete at runtime | Two-PC (disable), Ubuntu (delete) | Verified in the environments shown | Two-PC deletion remaining |
| R08 Recovery from failures | Two-PC | Verified for sensor and coordinator failure | completed |
| R09 Provider and virtual board | Ubuntu | Verified | completed |
| R10 Board identity bound to the flow | Two-PC (authorization), Ubuntu (failures) | Partially verified | Positive path completed, two PC failure cases remaining |

## Appendix B. Evidence

All paths are under [`docs/report/evidence/`](evidence/).

| Topic | Location |
| --- | --- |
| Windows A logs, broker log and analysis script | `lan-windows-a/` |
| Verified board identity on the live flow | `r10-lan/` |
| Revocation, reactivation, coordinator outage | `revocation/`, `reenable/`, `outage/`, `fault-watch/` |
| Crossplane and Stack4Things board lifecycle | `r09/` |
| Board failure and recovery | `r10/` |
| Mapping changes and flow deletion | `r10-mapping/` |
| Router recovery and cold boot | `recovery/` |

The [demonstration runbook](demo-runbook.md) gives the exact commands, and the [presentation](presentation.md) summarizes this report.
