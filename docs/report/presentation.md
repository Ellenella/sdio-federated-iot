# SDI/O-Based Federated IoT Resource Orchestration Using Kubernetes, Crossplane and Stack4Things

Slide deck, about 20 minutes: 10 minutes of slides and 10 minutes of live demonstration. Details and references are in the [report](report.md); commands are in the [runbook](demo-runbook.md).

---

## Slide 1. Title

**SDI/O-Based Federated IoT Resource Orchestration**

Using Kubernetes, Crossplane and Stack4Things: a smart traffic management case study

> **Speaker notes:** Introduce the team. The contribution is the management of shared IoT resources; traffic is the example.

---

## Slide 2. Problem and motivation

- Intersection A can plan better if it knows the traffic coming from B
- The two belong to different domains: sharing must be authorized and revocable
- A device and the data flow it supports are usually managed separately

> **Speaker notes:** If the two lifecycles are separate, a data flow can outlive the device that justified it.

---

## Slide 3. Objective and research questions

**One declarative system for devices and the data flows between domains**

1. **Federation:** can a flow be declared and revoked at runtime, with direct data exchange?
2. **Integration:** can verified infrastructure state control authorization?
3. **Resilience:** does each domain keep working when something fails?

> **Speaker notes:** Slides 8 to 10 answer these questions in the same order.

---

## Slide 4. The four technologies

| Technology | Role |
| --- | --- |
| Kubernetes | Holds the desired state of the flow (`IOFlow`) |
| Crossplane | Manages the board as a Kubernetes resource (`Device`) |
| Stack4Things | Registers the board and reports whether it is online |
| SDI/O coordinator | Turns both into short-lived grants |

> **Speaker notes:** The Stack4Things provider is the one published by MDSLab, built from a fixed commit with one small patch.

---

## Slide 5. Architecture

![System architecture](system-diagram.svg)

**Data goes directly from B to A. The manager only grants and revokes.**

> **Speaker notes:** Two physical PCs. Ubuntu runs inside PC A, so it is a separate environment but not a third machine.

---

## Slide 6. How a flow is authorized

1. The operator declares an `IOFlow`
2. The coordinator checks the board: allowlisted, correct ID, online, checked within the last 10 s
3. A accepts the route first, then B starts sending
4. Each grant is a lease of 1–10 s, renewed by polling

**No renewal means no flow.**

> **Speaker notes:** The lease expires on the agent itself, so revocation does not depend on reaching it.

---

## Slide 7. How it was tested

| Environment | What was tested |
| --- | --- |
| **Two PCs**, real agents and live data | Federation, revocation, sensor failure, coordinator outage |
| **Ubuntu**, real Crossplane and Stack4Things, reference agents | Board lifecycle, board failure, mapping changes, flow deletion |

> **Speaker notes:** State this distinction clearly. The infrastructure failures were not run with the Windows agents.

---

## Slide 8. Result 1: federation works

| Measure (two PCs) | Result |
| --- | --- |
| Samples received and accepted by A | 4,026 of 4,026 |
| Local-only after revocation | 1.43 s |
| First sample after reactivation | 2.61 s |
| Forbidden writes refused by Broker A | 6 of 6 |

> **Speaker notes:** The broker log shows the data arriving from PC B's own address, which confirms the direct path.

---

## Slide 9. Result 2: infrastructure controls the flow

| Test | Result | Environment |
| --- | --- | --- |
| Live flow authorized by the verified board | All 7 revisions | Two PCs |
| Provider restarted | Same board ID, no duplicate | Ubuntu |
| Wrong board ID | Refused | Ubuntu |
| Board offline | Source grant withdrawn | Ubuntu |
| Mapping removed | Grants gone within 0.5 s | Ubuntu |
| Flow deleted | Board unaffected | Ubuntu |

> **Speaker notes:** Crossplane still reported the board as Ready while it was offline, so the coordinator also asks IoTronic.

---

## Slide 10. Result 3: failures are contained

| Fault (two PCs, two runs each) | A in local-only mode | Recovery |
| --- | --- | --- |
| Sensor B stops | 5.0–5.1 s after the last sample | With the first new sample |
| Coordinator stops | 7.9–8.1 s after the stop | 12.4–13.0 s after it is ready |

**Light A kept cycling throughout.**

> **Speaker notes:** Most of the recovery time is a deliberate wait for old leases to expire.

---

## Slide 11. Live demonstration

1. Show the board in Kubernetes and in IoTronic
2. Show the live flow and Controller A using remote data
3. Disable the flow, then enable it again
4. Stop the coordinator, then restart it

> **Speaker notes:** Follow the presenter sequence in the runbook. A brief fallback caused by Wi-Fi delay is designed behaviour. If the flow does not return, continue with slide 12.

---

## Slide 12. Lessons learned

- **Status must be honest:** the flow once reported fresh data during an outage; corrected and retested
- **Short leases are a trade-off:** safer revocation, but sensitive to network delay
- **Clocks matter:** one PC was 15 s slow, enough to reject valid data

> **Speaker notes:** Controller A fell back three times without an injected fault, for between 2 and 6 s. Two were traced to delayed polls; the third was not investigated.

---

## Slide 13. Limitations and future work

- Infrastructure failures still to be tested with the Windows agents
- Ten-minute run without management still to be done
- One flow, one direction, a virtual board and simulated traffic

**Next:** close these test gaps, tolerate longer network delays, then add physical boards and more domains

> **Speaker notes:** Local autonomy and lifecycle integration are therefore reported as partially demonstrated.

---

## Slide 14. Conclusion

- Devices and data flows can be managed in one declarative workflow
- The state of the infrastructure decides whether data may flow
- Data stays direct, and each domain can work alone

**Questions?**

> **Speaker notes:** Return to slide 5 if questions concern the architecture.
