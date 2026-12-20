# R10 mapping lifecycle: remove, incorrect, correct, IOFlow deletion

**Evidence level: integrated, single host** (Ubuntu WSL2 + K3s + live Crossplane Device, IoTronic and
Lightning-Rod, sdio-spec-v1 coordinator). The agents are the Ubuntu reference agents
(`scripts/sdio_ref_agent.py`), **not** the Windows agents, and no MQTT data moves.

This complements `../r10/`, whose harness covers board **disconnection** but never removes the
operator **mapping** from a live flow or deletes the IOFlow. Producer: `r10_mapping_evidence.py`
(stored in the run directory, because of the code freeze; it reuses the helpers of
`scripts/r10_evidence.py`). Files are read-only. Check them with `sha256sum -c SHA256SUMS`.

## Runs

| Run | Result | Why kept |
|---|---|---|
| `20261220T2227Z-mapping` | 3 pass, M1 FAIL | **Harness defect.** M1 read the reason from operator `status`, which is refused for an unmapped resource (by design). It got an error object, so the check failed, and the "0.7 s" figure only timed that refused call. The system was correct: the reconciler log shows `phase=Denied reason=board ineligible: no operator boardMapping for intersection-b/sensor-b` at 23:26:59.316. The script version that produced this run was not kept. |
| **`20261220T2231Z-mapping`** | **4/4 pass** | **Current result.** Fixed M1: times against the agents' grant state and the IOFlow status. |

## Current result (`20261220T2231Z-mapping`)

| Test | Result | Key observation |
|---|---|---|
| M1 mapping removed from live flow | pass | after the remove call returned: B's source and A's destination gone ≤ 0.5 s; IOFlow `Denied: board ineligible: no operator boardMapping for intersection-b/sensor-b` 1.7 s; operator `status` refused for the unmapped resource |
| M2 incorrect mapping refused | pass | wrong board ID → `board ID does not match the provider-recorded board for this Device`; unknown Device → `device is not on the operator allowlist`; nothing stored; no grant for 8 s |
| M3 correct mapping restores flow | pass | eligible 0.7 s, configured 0.6 s later on a new revision (2 → 3); same managed UID and board ID |
| M4 IOFlow deletion preserves board | pass | IOFlow gone 4.3 s after the delete (finalizer cleared after both removal ACKs); Device Ready, same UID and board UUID; IoTronic board `online`; exactly one board. Re-applying `kubernetes/examples-ioflow-b-to-a.yaml` gave a Configured flow 3.0 s later |

Side effect: each M4 re-applies the IOFlow, so `sdio/b-sensor-to-a-remote-1` now has UID
`65715128-852b-4676-965a-4bc5cba2d64f`, and its revisions restart at 1 (was `7c6582ec…`, r42).
Backups taken before the runs (IOFlow YAML, Device YAML, coordinator SQLite) are in
`~/.local/state/sdio/backups/backup-20261220T222644Z/` (0600, outside the repository).
