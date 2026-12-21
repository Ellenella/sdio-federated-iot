# Handoff: Ubuntu WSL2 → Windows A (OpenCode)

```text
From / to:      Ubuntu WSL2 management session -> Windows A owner
Environment:    Ubuntu 22.04 on WSL2 (mirrored networking) running ON Windows A. Nothing was run on native Windows A or on B.
Git:            branch master, no commits; all files untracked. Nothing staged or committed.
Contract:       provisional-ubuntu-v1 (proposal, NOT agreed). Profile: isolated.
Spec docs:      AGENTS.md and docs/implementation-*.md are NOT in the repo; Ubuntu worked from skills/sdio-* only.
```

## 0. MQTT and WAMP are two separate planes

| Plane | Technology | Carries | Who |
|---|---|---|---|
| **Data** | **MQTT 5** (native Mosquitto A and B), B → A **directly over TLS** | sensor observations (B sensor → A DestinationMapper → A controller input) | A + B. **Ubuntu never relays MQTT.** |
| **Management** | **WAMP over WSS** (Crossbar router + coordinator in Ubuntu WSL) | register, discover, poll assignments, ACK install/removal, one-shot snapshots | Shared agent on A and B ↔ Ubuntu |

WAMP tells A *which* B source may feed *which* A input slot, for *how long*, and at *which* revision. The data itself still flows over MQTT, directly from B to A. Without management, both intersections keep running on local timing (E1).

## 1. Files created or changed (Ubuntu-owned only)

- `src/federation/`: `contracts.py`, `sqlite_store.py`, `route_allocator.py`, `coordinator.py`, `board_verifier.py`, `snapshots.py`, `wamp_authz.py`, `wamp_service.py`, `errors.py`, `super_broker/main.py`
- `src/sdio/`: `reconciler.py`, `kube_client.py`, `ioflow.py`. `src/integrations/stack4things/adapter.py` is deliberately unwired.
- `config/crossbar/config.template.json`, `config/management/example.toml`
- `kubernetes/crds/ioflows.sdio.local.yaml`, `kubernetes/rbac/reconciler.yaml`, `kubernetes/examples-ioflow-b-to-a.yaml`. **None of these are applied.**
- `scripts/gate0_inventory.sh`, `validate_crossbar_config.py`, `render_crossbar_config.py`. `tests/isolated/*`, `conftest.py`, `docs/ubuntu/*`

**No Windows A file was touched** (`common/`, `sensor.py`, `light.py`, `traffic_controller.py`, `input_mapper.py`).

## 2. What Ubuntu expects from and provides to Windows A

### 2a. WAMP management endpoint (provided by Ubuntu, NOT running yet)

| Key | Value / placeholder |
|---|---|
| URL | `wss://sdio-mgmt.lab:8443/ws` |
| A hosts entry (proposed) | `127.0.0.1  sdio-mgmt.lab`. Mirrored WSL shares loopback with A. |
| Realm | `sdio` |
| authid | `intersection-a` |
| Router role (assigned by Crossbar) | `agent-intersection-a` |
| Auth | WAMP ticket over TLS. Secret in env `SDIO_TICKET_INTERSECTION_A` or a 0600 file, delivered out of band. |
| TLS trust | `cafile=<path to lab ca.crt>`, hostname check ON, CA used for this connection only. Never `verify=False`. |
| Max message | 64 KiB |

The agent/WAMP client code is **B-owned (`wamp_client.py`, `agent.py`) and runs on A with A's config**. Windows A supplies the config values above plus the DestinationMapper interface (2c).

### 2b. Procedures (exact URIs, `match=exact`)

| A's agent CALLS | Purpose |
|---|---|
| `sdio.coordinator.v1.register` | `{"inventory":[{"resource_id","kind","exportable"}]}`. A's light/inputs are `exportable:false`. |
| `sdio.coordinator.v1.poll_assignments` | returns `{contract, outcome, assignments[], removals[], detail}` |
| `sdio.coordinator.v1.ack_route` | `{flow_uid, route_revision, role, kind:"install"\|"removal", offer_seq}` |
| `sdio.coordinator.v1.discover` | exportable resources of other domains |
| `sdio.coordinator.v1.request_snapshot` | `{source_domain, source_resource, correlation_id, timeout_seconds≤5}` |

| A's agent REGISTERS (only coordinator may call) | |
|---|---|
| `sdio.agent.v1.intersection-a.read_local` | one correlated local reading |
| `sdio.agent.v1.intersection-a.controller_sync` | **Semantics unknown to Ubuntu. A must confirm or remove it.** |

A cannot register or call `intersection-b` URIs. The router denies it, and the coordinator rejects it again.

### 2c. Destination assignment → DestinationMapper (A-owned)

Each assignment that has `role="destination"` and `domain_id="intersection-a"` carries:

`flow_uid, flow_generation, route_revision, role, domain_id, session_id, source_domain, source_resource, destination_domain, destination_target, schema ("sdio.observation.v1"), lease_seconds (≤10), offer_seq` (plus `admitted_*` board fields, which are null in the isolated profile).

Rules Ubuntu relies on:
1. **Deadline = local monotonic poll-start + `lease_seconds`.** Expiry runs locally and doesn't need WAMP. An ACK never extends the deadline.
2. **At most one binding per `destination_target`.** Ubuntu never offers a new revision while an old one may still be effective.
3. **Install ACK only after actual SUBACK** on A's ingress, echoing `offer_seq`. **Proposal for review:** re-ACK (same revision, new `offer_seq`, no resubscribe) after each renewal. Without it, B's source lease shrinks to 0. That's safe, but the flow stops.
4. **B's source grant is offered only after A's destination install ACK.**
5. **`removals[]`**: unsubscribe, clear cached remote input, then ACK with `kind="removal"`. Retain the removed route's identity so a retried ACK stays idempotent.
6. **Poll outcome other than `ok`** (`error`, `timeout`, `not_registered`) is **not authoritative**. Keep current local deadlines. On `not_registered`, register again.
7. Identifiers (`destination_target`, resource ids) must match `^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`, for example `remote-input-1`.

### 2d. MQTT (A + B data plane; Ubuntu only reports conflicts)

- **Conflict found:** WSL runs an enabled Mosquitto on `127.0.0.1:1883`. Under mirrored networking, A's `localhost:1883` may hit the **WSL** broker instead of native Mosquitto A. Ubuntu proposes disabling it, which needs approval.
- Port 1884 (planned peer/TLS listener test) is free inside WSL. The Windows-side test hasn't been done.

## 3. Tests run (all ISOLATED: fake clocks, in-process, NOT R01–R10, LAN, Crossbar or provider evidence)

| Test | Result |
|---|---|
| `python3 -m pytest -q -m isolated` (WSL, Py 3.10, pytest 6.2.5) | **91 passed** |
| Mutation check of 5 core guarantees | each one caught |
| Static Crossbar config validation | OK. **Not** `crossbar check` (Crossbar isn't installed). |
| `kubectl apply --dry-run=client` CRD + RBAC | accepted, not applied |
| LAN / WSS / MQTT / TLS / auth / ACL | **NOT RUN** |

## 4. Blockers and decisions needed from Windows A (before any LAN test)

1. **Address.** WSL sees A at **10.174.114.82/24**, not 10.99.201.82. Confirm with `ipconfig` and say whether a DHCP reservation is possible.
2. **Firewall report (read-only, admin PowerShell).** Inside WSL, the K3s API 6443, kubelet 10250, Traefik 80/443 and ssh 22 answer on A's LAN address. Send the output of:
   ```powershell
   Get-NetFirewallHyperVVMSetting -PolicyStoreSourceType Hypervisor -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
   Get-NetFirewallHyperVRule -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
   Get-NetTCPConnection -State Listen -LocalPort 1883,1884,8443 -ErrorAction SilentlyContinue | Select LocalAddress,LocalPort,OwningProcess
   ```
3. **Decision: exposure path.** Mirrored (recommended) plus a Hyper-V rule allowing only 8443 from B, with default-block inbound. NAT port-forward is the fallback.
4. **Decision: 1883.** May Ubuntu disable the WSL Mosquitto?
5. **Decision: hostname.** Is `sdio-mgmt.lab` OK (A → 127.0.0.1, B → A's LAN IP)? The certificate would carry that name only, with no IP addresses.
6. **Contract review with B:** `offer_seq` plus re-ACK on renewal, `removals[]`, `not_registered`, per-domain router roles, identifier pattern, `controller_sync` meaning.
7. **Missing spec:** please add `AGENTS.md` and `docs/*.md` to the repo so all three sessions check against the same text.
