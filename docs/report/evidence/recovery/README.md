# Management-plane recovery: boot race and router (Crossbar) restarts

**Evidence level: integrated, single host** (Ubuntu WSL2 + K3s, integrated profile, live IoTronic
board). The agents are the Ubuntu reference agents, **not** the Windows agents, and no MQTT data
moves. Not LAN or E-test evidence.

## The defect (2026-12-20 23:09 CET, cold WSL start)

Crossbar's start took longer than the unit's 30 s socket check, so systemd restarted it. The
coordinator and reconciler had `Requires=sdio-crossbar.service`, so their start jobs failed with
`Dependency failed` and were never retried. The IOFlow then kept a stale `Configured r35`, because
the reconciler that would have updated it was not running. Journal lines:
`20261220T2250Z-bootrace/baseline-2309-journal-before-fix.log`.

## The fix (code freeze lifted for this fix only)

Federation protocol, lease durations, data path, authentication and authorization are unchanged.

| Where | Change |
|---|---|
| `scripts/sdio_mgmt.sh` units | `Wants=` instead of `Requires=`; `Restart=always` + `StartLimitIntervalSec=0`, so systemd never gives up and a manual stop is still honoured; Crossbar socket wait 30 s → 120 s with `TimeoutStartSec=180` |
| `federation/wamp_service.py` | `RECONNECT_POLICY` on both transports: unlimited retries, backoff capped at 5 s (autobahn's default cap is 300 s); same ticket login, same TLS verification |
| `federation/wamp_service.py` | one ticker per process. `on_join` runs again on every reconnect, and before the fix each rejoin would have started another ticker. Ticks continue while disconnected, so leases still expire on schedule |
| `sdio/controller/main.py` | one pass loop for the life of the process. With no attached session every RPC fails at once (`RouterNotConnected`), so the existing ManagementUnreachable → Degraded logic also covers router loss and a router that is down at start. 10 s first-join grace |

A reconnect grants nothing by itself. The router sees a new session, the agents' old session
UUIDs are stale (`sdio.error.stale_session`), and the agents must register again. Routes come
back only on a new revision, after both ACKs.

## Runs

| Run | Result | What it shows |
|---|---|---|
| `20261220T2245Z-router` | **3/3 pass** | S1 graceful Crossbar restart, S2 SIGKILL (systemd restarts it), S3 Crossbar stopped 20 s. In each: coordinator and reconciler kept their PIDs and NRestarts; one rejoin, never a second `coordinator ready`; IOFlow `ManagementUnreachable=True` while down (S3 also `Degraded / management unreachable`); flow Configured on a new revision (2→3, 3→4, 4→5). Producer: `router_recovery_evidence.py` |
| `20261220T2250Z-bootrace` | **pass** | Reproduces the 23:09 sequence: a temporary drop-in (`dropin-used.conf`, removed afterwards) fails Crossbar's **first** start. Crossbar failed at 23:42:28. The coordinator and reconciler **started anyway**, with no `Dependency failed`. systemd restarted Crossbar at 23:42:37; the reconciler joined at 23:42:37.5 and the coordinator was ready at 23:42:38.1, with no manual action |
| `20261221T0024Z-coldboot` | **recovered unaided, after a network fault** | Real cold boot while PC A had another address. Crossbar could not bind and kept retrying; once the address returned, the coordinator was ready in 18 s with no manual action (`NOTE.md`). A cold boot on the lab network from the start has not been recorded with `coldboot_check.sh` |

Regression after the fix: 195 passed, 2 skipped (isolated, system Python) and 204 passed (venv,
including host-mode against a real Crossbar). New tests: `tests/isolated/test_reconnect.py`.
