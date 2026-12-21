# R10 evidence: SDIO management plane ↔ live IoTronic (integrated profile)

**Evidence level:** integrated, single host (Ubuntu WSL2 on Windows A + local K3s). The agents are
the Ubuntu reference agents (`scripts/sdio_ref_agent.py`) on loopback WSS, **not** the Windows A/B
agents, and no MQTT data moves. This is **not** LAN, Windows or E1–E4 evidence.

Producer: `env -u PYTHONPATH .venv/bin/python scripts/r10_evidence.py` (T1–T9), and for T10
`scripts/r10_linger_evidence.py`, run right after a `wsl --shutdown` + restart (read-only towards the stack;
it only connects the two reference agents). Each run directory is
kept exactly as written, plus a `SHA256SUMS` file. Files are read-only: check them with
`sha256sum -c SHA256SUMS` inside the directory. The script refuses to write into an existing
run directory, and it rewrites `results.json` after every test (`"complete": false` until the
end), so an interrupted run keeps what it measured.

## Runs

| Run | Result | Why kept |
|---|---|---|
| `20261220T152037Z` | 4 pass, 5 FAIL, 1 not-run | **Defect found.** Evidence was up to 4.7 s old when a grant was offered; with a 6 s TTL, B's source lease (~1 s) was shorter than its 2 s poll, so grants lapsed and the flow churned. Fixed by a 1 s observer, consuming the result on every tick, TTL 10 s, and the `min_safe_evidence_ttl()` startup guard (see `docs/ubuntu/phase3-management-integration.md` §1). |
| `20261220T153853Z` | **Interrupted** in T9; no `results.json` (the script wrote it only at the end back then) | At 16:43:27 CET the WSL user session restarted. That matches the time the linger setting was being changed, so the cause is inferred from timing. The user systemd manager, every SDIO unit, the harness and the K3s containers stopped in the same second. T1–T8 passed per `timeline.log`. The run's rogue Device was left behind and deleted by hand at 16:50. |
| `20261220T155149Z` | 8 pass, **T9 FAIL**, 1 not-run | **Harness defect.** `systemctl is-active` is true at exec (`Type=simple`), about 1.4 s before the coordinator registers its procedures. The restarted reference agents called `register`, got `wamp.error.no_such_procedure` and exited (stderr was discarded). The coordinator was fine. Fix: the reference agent now retries `register` (non-authoritative), the harness waits until the coordinator answers, and agent stderr is kept. |
| **`20261220T160002Z`** | **9 pass, 1 not-run** (`complete: true`) | **Current result for T1–T9.** In T9 each agent hit `no_such_procedure` once (`register-retry` at t = 238.05 s) and recovered. |
| `20261220T161355Z-linger` | T10 **FAIL** | **Checker defect.** `ioflow_phase()` returns `phase/revision` (`Configured/24`); the check compared it with `Configured`. The reconciler log shows `phase=Configured rev=24` at 17:14:03, about 1 s after the flow. Nothing in the stack failed. |
| **`20261220T161524Z-linger`** | **T10 pass** | **Current result for T10.** Same boot, about 1.5 min later; nothing was started or restarted by hand between the runs. |
| **`20261220T2216Z-specv1`** | **9 pass, 1 not-run** (`complete: true`) | **Re-run under sdio-spec-v1** (the coordinator contract live since 19:13 CET; all runs above used provisional-ubuntu-v1). Same harness, unchanged. Revisions 36–40. Each agent hit `register-retry` once in T9 and recovered. T10 not re-run (needs a `wsl --shutdown`). |

## Re-run under sdio-spec-v1 (`20261220T2216Z-specv1`)

| Test | Result | Key observation |
|---|---|---|
| Authorized lookup + online board | pass | eligible 1.1 s; flow Configured 2.9 s after the agents started (r36) |
| Unauthorized lookup / invalid mapping | pass | rogue Device and foreign board refused; 0 IoTronic GETs for the rogue board; board-reader SA `can-i get` rogue = `no` |
| Offline board (Lightning Rod → 0) | pass | pod gone 32.5 s after scale-down; offline 1.2 s, ineligible 1.9 s after the pod was gone; B's source grant cut 0.0 s after offline |
| Board reconnection | pass | online 11.9 s after scale-up, configured 2.5 s later (r36 → r37) |
| IoTronic API unavailable | pass | soft failure 4.2 s; ineligible 3.6 s later; grant cut at once; online 7.9 s after restore (r39) |
| Provider restart | pass | one board with that name, same UUID and Device UID |
| Management plane restart | pass | coordinator answering 3.4 s, eligible 2.5 s later, configured 8.8 s later (r40); 23.9 s total |

## Earlier result under provisional-ubuntu-v1 (`20261220T160002Z`)

| Test | Result | Key observation |
|---|---|---|
| Authorized device lookup | pass | mapping = allowlisted Device's board UUID |
| Online board detection | pass | ready + online + eligible; flow configured |
| Unauthorized device lookup | pass | non-allowlisted Device and foreign board id rejected; **0 IoTronic GETs** for the rogue board; board-reader SA `can-i get` rogue = `no` |
| Invalid board mapping | pass | rejected before IoTronic |
| Offline board (Lightning Rod → 0) | pass | pod gone → offline 0.6 s, → ineligible 1.1 s; B's source grant cut 0.0 s after offline |
| Board reconnection | pass | online 10.1 s after scale-up, configured 3.1 s later (new revision) |
| IoTronic API unavailable (conductor → 0) | pass | soft failure 0.7 s; evidence expired → ineligible 6.7 s later (≤ 10 s TTL); grant cut at once; back online 8.1 s after restore |
| Provider restart | pass | one board with that name, same UUID and Device UID, still eligible, no route churn (rev 21 → 21) |
| Management plane restart (all 3 units) | pass | coordinator answering 2.1 s, eligible 3.3 s, configured 1.3 s later (rev 21 → 22), IOFlow updated by reconciler; 17.2 s total |
| Ubuntu/WSL restart (linger) | **pass** (run `20261220T161524Z-linger`) | user ran `wsl --shutdown`; boot 17:10, no login: crossbar + k3s active at +39 s; coordinator **failed closed 16×** (`board evidence source not usable`) until IoTronic answered, ready at 17:11:57 (+102 s); all pods ready; board eligible before any agent; flow configured 4.0 s after the agents connected (rev 26), IOFlow `Configured` 2.8 s later |

The Lightning Rod and conductor pods take about 32 s to exit after scale-down (they ignore
SIGTERM upstream). Bounds are measured from the moment the pod is gone.

## Unplanned observation (not a controlled test)

The interruption of run 2 also showed recovery after a restart with linger on. The units came
back without a login (crossbar 16:45:07). The coordinator **failed closed** 17 times while
Keystone was still refusing connections (`FailClosedError: board evidence source not usable`).
It joined at 16:46:17 once Keystone was up. The controlled linger test (T10) has since passed, with
the same fail-closed pattern.
