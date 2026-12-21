# Phase 3: Ubuntu management plane ↔ live IoTronic (integrated profile)

Scope: Ubuntu WSL2 (on Windows A) + local K3s only. Nothing on either Windows PC was touched,
and no LAN federation test was run. Date: 2026-12-20.

## 1. Architecture

```mermaid
flowchart LR
  subgraph Ubuntu["Ubuntu WSL2 (systemd --user, linger)"]
    CB["sdio-crossbar<br/>WSS :8443 (agents) + Unix socket (services)"]
    CO["sdio-coordinator<br/>single SQLite writer"]
    OBS["board observer thread<br/>(BackgroundEvidenceSource)"]
    RC["sdio-reconciler"]
    OPC["sdio_operator.py<br/>(Unix socket only)"]
  end
  subgraph K3s["K3s (ClusterIP only)"]
    DEV["Crossplane Device<br/>(provisioning state)"]
    KS["Keystone"]
    IOT["IoTronic API<br/>(operational state)"]
    LR["Lightning Rod<br/>(virtual board)"]
  end
  OPC -- "operator role" --> CB --> CO
  RC -- "sync_intents / flow_status" --> CB
  CO -- "cache only" --- OBS
  OBS -- "get Device (board-reader SA,<br/>resourceNames = allowlist)" --> DEV
  OBS -- "token (sdio-reader)" --> KS
  OBS -- "GET /v1/boards/{uuid}" --> IOT
  LR -- "WAMP (TLS verified)" --> IOT
```

### Three states, kept apart

| State | Source | Where it shows |
|---|---|---|
| Provisioning | Crossplane `Device` Ready/Synced + `spec.forProvider.uuid` | `board_status.provisioning_state` (`ready`, `not-ready`, `not-created`, `deleting`, `unknown`, `unauthorized`) |
| Operational | IoTronic `GET /v1/boards/{uuid}` → `status` (+ a WAMP `session`) | `board_status.operational_state` (`online`, `offline`, `absent`, `unknown`, `not queried`) |
| Flow | SDIO route lifecycle (coordinator) | `board_status.flows[]` (`configured`, revision, decision/reason), IOFlow `.status` |

Only `eligible` (fresh `MATCHED` evidence, TTL **10 s** in the integrated profile, counted from the observation's **start**) admits a flow. `Ready=True` never does on its own: the Device must be Ready **and** IoTronic must report the board `online` with a session. R09 showed Ready stays True while the board is offline.

### Where the calls run

`Coordinator.tick()` runs on the single SQLite writer thread. The real Device and IoTronic calls run on a separate observer thread every **1 s**. `refresh()` consumes the latest cached, timestamped result on **every tick** (1 s), so a hung IoTronic can't delay agent polls or ACKs. A result older than the TTL counts as a soft failure, so evidence expires on schedule and the system fails closed. Operator `set_board_mapping` resolves the Device on a third thread before the write.

### Evidence TTL: why 10 s, not the proposed 6 s (defect found in R10 run 1)

Leases are chained by design: destination ≤ remaining board proof; source ≤ the destination's confirmed lower deadline − 1 s poll latency − the A/B poll gap. In the first live R10 run (`20261220T152037Z`), the evidence was up to 4.7 s old when a grant was offered: the observer ran every 2 s *and* refresh was throttled to every 2 s, plus the observation's own duration. With a 6 s TTL, B's source lease was ~1 s, shorter than its 2 s poll, so every grant lapsed and the flow churned through a new revision every ~8 s. All "flow configured again" checks failed because of this.

The fix: the observer runs every 1 s and refresh consumes every tick, so worst-case age ≈ 2.5 s. The TTL becomes 10 s, enforced at startup by `min_safe_evidence_ttl()` = observer period + observation budget + tick + poll latency + A/B gap + one poll + 1 s flooring = **9 s**. A smaller TTL makes the coordinator refuse to start. Live after the fix: destination ≈ 8 s, source ≈ 5 s, one install per agent and no expiries over 45 s. A regression test replays the live timing with a fake clock: 6 s → source lease ≤ 2 s (the failure is reproduced), 10 s → ≥ 3 s.

Trade-off: when IoTronic is **unreachable** (soft failure), grants now stop within ≤ 10 s (TTL) instead of ≤ 6 s. A **definite** offline, mismatch or not-found invalidates immediately and bumps the epoch, so the cutoff is unchanged in that case.

## 2. Authorization at the SDIO boundary

The upstream IoTronic build lets any project read any board by UUID (`provider-review.md`). That weakness is **unresolved upstream**: it isn't fixed, only contained. SDIO never relies on IoTronic for authorization:

1. **Operator role.** `sdio.operator.v1.{set_board_mapping, remove_board_mapping, list_board_mappings, board_status}` can only be called by role `operator`. That principal (`sdio-operator`, fifth ticket) exists **only on the Unix service socket**; the validator rejects it on the LAN listener. The router denies every other role, and the coordinator checks the role again.
2. **Identity from the Device, not from the caller.** `set_board_mapping` takes `(domain, resource, device[, board_id])`. The managed UID and board UUID come from the Crossplane Device; a supplied `board_id` is only an expectation that must match. Rejected: a Device not on the operator allowlist (`[board] allowed_devices`), an absent, deleting or not-Ready Device, a Device with no recorded board, a mismatching or malformed board id, and a board already mapped to another resource.
3. **Re-checked on every observation, before IoTronic.** Scope `s4t`, the board id must be a UUID, the managed UID must be the `metadata.uid` of an **allowlisted** Device, and the board UUID must equal that Device's provider-recorded UUID. Any failure → `MISMATCH`, and IoTronic isn't called.
4. **Kubernetes enforces the allowlist too.** SA `sdio-system/sdio-board-reader` has `get` on `devices.iot.s4t.crossplane.io` limited by `resourceNames` to the allowlist. No list/watch, no Secrets, no writes.
5. **Least-privilege IoTronic identity.** Keystone user `sdio-reader` (roles `reader`, `user_iot` on project `sdio-reader`). Its password is in a 0600 file, held in memory as `Secret` (masked in repr), and never logged or put in config.

`board_status` for an unmapped resource is rejected, and it never triggers an IoTronic call (it reads the cache).

## 3. Deployment (Ubuntu)

| Step | Command |
|---|---|
| Linger (once, sudo) | `sudo loginctl enable-linger ellen` |
| Operator ticket (once) | `scripts/sdio_mgmt.sh operator-ticket && scripts/sdio_mgmt.sh render` |
| Board identity + config (once) | `scripts/sdio_mgmt.sh board-config` (board-reader RBAC + kubeconfig, reader password file, `[board]`) |
| Profile | `scripts/sdio_mgmt.sh profile integrated` then `systemctl --user restart sdio-coordinator` |
| Map a board | `env -u PYTHONPATH .venv/bin/python scripts/sdio_operator.py set intersection-b sensor-b sdio-r09-board-1` |
| Inspect | `... sdio_operator.py status intersection-b sensor-b` / `list` |
| Add a board | add the Device name to `[board] allowed_devices` **and** to `resourceNames` in `kubernetes/rbac/board-reader.yaml`, `kubectl apply` it, restart the coordinator |
| Back to isolated | `scripts/sdio_mgmt.sh profile isolated` + restart (mappings stay stored and unused) |

Python environment: `requirements.txt` (direct pins), `requirements-lock.txt` (full venv).

Integrated startup **fails closed** (the unit restarts every 3 s) if the reader password file is missing or not 0600, Keystone rejects the credentials or is unreachable, or the Device API can't be read. If the S4T Services are recreated, their ClusterIPs change: re-run `board-config` after removing `[board]`.

## 4. Results

See `docs/report/evidence/r10/README.md`.
