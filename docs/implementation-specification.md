# Declarative SDI/O federation with Kubernetes, Crossplane and Stack4Things
## Technical implementation specification and coding contract

**Version:** 1.0 — proposed integrated lab contract  
**Date:** 15 December 2026  
**Target:** January 2027 distributed systems examination  
**Deployment:** two physical PCs. Windows A hosts native edge A and Ubuntu management in WSL2. Windows B runs native edge B.
**Status:** design, not an implemented or tested system

This document is the coding contract for the minimum viable prototype (MVP). It supersedes the earlier all-MQTT, centrally relayed specification where the designs conflict. The application is two simulated road intersections; the project contribution is software-defined, authorized, cross-domain I/O binding and lifecycle management, not traffic optimization. The selected architecture is **centralized control over WAMP, direct inter-domain sensor delivery over MQTT**. All interfaces and project-specific names below are proposed contracts to implement, not existing Stack4Things or Crossbar APIs. The integrated deliverable connects board lifecycle evidence to route admission and renewal. Smart traffic is the case study. See [the design](detailed-software-design.md) and [Ubuntu procedure](implementation-ubuntu-management.md).

### How to use this document

Start with §§3–7 and the first code commit in §13. The two developers should agree on the message models and topic builders before working separately. Use §§8–10 as the exact interface contract when integrating the Windows and Ubuntu workstreams. Use §14 as the acceptance checklist, not as a list of results already obtained.

**Contents:** [1 Scope](#1-scope-and-requirements) · [2 Design decisions](#2-reference-architecture-and-design-decisions) · [3 Deployment](#3-physical-deployment-and-communication-paths) · [4 Stack](#4-technology-and-environment) · [5 Repository and modules](#5-repository-and-module-contracts) · [6 Configuration](#6-shared-configuration-and-identity) · [7 MQTT data plane](#7-data-plane-contract-mqtt) · [8 WAMP control plane](#8-control-plane-contract-wamp) · [9 State and reconciliation](#9-coordinator-state-persistence-and-reconciliation) · [10 Kubernetes](#10-kubernetes-interface) · [11 Security](#11-security-and-isolation-contract) · [12 S4T/Crossplane](#12-stack4things-and-crossplane-integration-gate) · [13 Implementation runbook](#13-development-runbook-and-build-order) · [14 Tests](#14-tests-observability-and-evaluation) · [15 Definition of done](#15-definition-of-done-and-open-decisions)

## 1. Scope and requirements

| ID | Requirement | Acceptance evidence |
|---|---|---|
| R01 | Each intersection operates independently | Both local loops work with Ubuntu disconnected |
| R02 | Register and discover an exported sensor by capability | Authorized request finds Sensor B; denied request leaks no metadata |
| R03 | Read one remote snapshot without creating a stream | One correlated response; Controller A remains local-only |
| R04 | Declaratively bind a remote sensor to a local input | Applying an `IOFlow` creates a live route, without restarting Controller A |
| R05 | Deliver stream directly between the domains | Packet capture/log correlation shows B-to-A MQTT data, not a central relay |
| R06 | Enforce sharing permissions | Unauthorized peer cannot publish to local control or application inputs; unassigned ingress is rejected |
| R07 | Disable/delete a binding at runtime | No further accepted observations on revoked revision; controller falls back |
| R08 | Recover from sensor failure and management failure | Fresh data only after reconciliation; local loop never stops |
| R09 | Verify the provider and a virtual board | §12.3 identity, restart and cleanup record |
| R10 | Bind that verified identity to the actual sensor flow | §12.3 positive, negative, recovery and revocation tests |

**Non-goals:** real traffic lights, public-road deployment, traffic safety certification, traffic optimization, automatic network routing/SDN, a highly available control plane, Kubernetes on Windows, general remote actuation, arbitrary remote execution and automatic multi-provider failover. Do not claim scientific novelty without literature comparison. Keep one direction (B → A) and one continuous flow in the MVP; code should be reusable with A/B reversed later.

## 2. Reference architecture and design decisions

The supplied reference sequence (page 32, `review4.png`) shows Robot → Broker 1 → Super Broker → Broker 2 for the request and Sensor → Broker 2 → Broker 1 → Robot for subsequent delivery. The detailed forwarding diagram (`review5.png`) shows an external forwarding check, destination forwarder, and publication to the destination topic. This supports separating forwarding coordination from runtime delivery; it does not prescribe MQTT or the exact APIs in this document.

| Reference concept | Implementation mapping | Qualification |
|---|---|---|
| Infrastructure management | Kubernetes, Crossplane, Stack4Things | External operation still to verify |
| Northbound interface | Kubernetes API with `IOFlow`; optional domain snapshot RPC | Administrative desired state vs application query |
| Controller I/O flows | Custom Python reconciler | Resolves, authorizes, observes and revokes bindings |
| Network topology controller | Static domain endpoint inventory and observed reachability | No actual SDN controller implemented |
| Southbound interface | WAMP registration, assignment polling, acknowledgments, health | Project-specific procedures |
| NET router | Existing LAN and host network | No programmable packet switching |
| I/O router | Domain agent with source forwarding and destination mapping | Prototype approximation, not confirmed equivalent to original I/O router |
| Broker 1 / Broker 2 | Mosquitto on Windows | Hybrid adaptation, not original WAMP broker implementation |
| Super Broker | Crossbar router + custom Python coordinator | Crossbar routes control RPC; coordinator owns registry/policies |
| Robot / Sensor | Traffic controller or requester CLI / simulated vehicle sensor | Simulated workload |

**ADR-01: direct forwarding.** Prefer direct B-to-A MQTT on a reachable private LAN. Ubuntu configures it but does not relay the continuous observations. If the LAN blocks peer traffic, fix connectivity or explicitly approve a centrally relayed alternative; do not silently implement both.

**ADR-02: hybrid protocols.** MQTT 5.0 locally and for peer observations; WAMP over WebSocket for management. No general MQTT↔WAMP bridge is needed. A one-shot snapshot is an explicit exception: a single observation may be returned over WAMP RPC through the coordinator; it is not the stream path. If exact reference fidelity demands even snapshots be returned directly, revise E2 with the professor.

**ADR-03: declarative scope.** One project CRD, `IOFlow`, initially. Inventory and simple allowlists are configuration plus SQLite. The coordinator receives desired-state snapshots from the reconciler; only Kubernetes owns desired continuous-flow intent.

**ADR-04: failure policy.** Existing direct streams may survive a brief management outage. Renewable short-lived assignments bound how long unmanaged streams remain active; local control never depends on renewal. This is intentionally different from a centralized relay, whose stream stops immediately on relay failure.

## 3. Physical deployment and communication paths

```text
                      UBUNTU (management)
              Kubernetes API: IOFlow spec/status
                            |
                   SDI/O reconciler (Python)
                            |
                 Crossbar / WAMP router
                            |
                 Super Broker coordinator
                 registry + policy + SQLite
                      /             \
             WAMP control           WAMP control
                    /                 \
        WINDOWS PC1 (A)             WINDOWS PC2 (B)
        Domain Agent A              Domain Agent B
              |                         |
 Sensor A -> Mosquitto A          Mosquitto B <- Sensor B
              |     ^                   |       |
 Controller A |     +--- MQTT/TLS ------+       Controller B
       |      |       B agent publishes          |
    Light A   |       to A ingress             Light B
              +-- Agent A maps ingress to stable local input

 Infrastructure evidence on Ubuntu WSL2, joined at admission:
 Kubernetes managed resource -> Crossplane provider -> Stack4Things API
   observed identity + IoTronic verification -> registry -> grant eligibility
```

The arrows are logical, not physical wiring. The exact continuous stream path is:

```text
Sensor B → Mosquitto B → Agent B → Mosquitto A → Agent A
         → local input topic on Mosquitto A → Controller A
```

Source agent B uses **two MQTT clients**: one subscribes to its own Broker B; another publishes to Broker A's authenticated LAN listener. Destination agent A subscribes to its own Broker A ingress and republishes only validated observations onto a local controller input. Neither local traffic controller has a peer broker address or WAMP credentials. No permanent all-topic bridge. The Stack4Things internal router remains separate unless a real integration justifies sharing it.

| Machine | Processes | Persistent state |
|---|---|---|
| PC1 / `intersection-a` | Mosquitto A, Sensor A, Controller A, Light A, Agent A | Configuration, credentials, experiment logs |
| PC2 / `intersection-b` | Mosquitto B, Sensor B, Controller B, Light B, Agent B | Same code, different configuration/identity |
| Ubuntu / `sdio-mgmt` | Crossbar, coordinator, SDI/O reconciler, K3s; S4T/Crossplane after gate | SQLite volume, K8s objects, policies, logs |

### 3.1 Endpoint contract

Use stable LAN DNS names or DHCP reservations. Values below are examples; substitute tested hostnames/IPs. Certificates must match the name actually used.

| Endpoint | Protocol | Clients | Proposed address |
|---|---|---|---|
| Local broker A/B | MQTT 5 | Local processes only | `127.0.0.1:1883` |
| Peer ingress A | MQTT 5 over TLS | Agent B only | `intersection-a.lab:8883` |
| Central WAMP (host test) | WSS | A/B agents and trusted management components | `wss://sdio-mgmt.lab:8443/ws` |
| Central WAMP (K3s) | WSS via NodePort | A/B agents | `wss://sdio-mgmt.lab:30443/ws` |
| Kubernetes API | HTTPS | Ubuntu reconciler/operator | K3s kubeconfig or in-cluster service |

No peer ingress on B is required for B→A. No Windows inbound WAMP port: agents initiate sessions to Ubuntu. Use separate ports/realms for project Crossbar and Stack4Things internal services. NodePort is a proposed exposure method; confirm firewall, WSL2 exposure and TLS before deployment. Local MQTT on loopback is authenticated; TLS on peer and WAMP LAN connections. A disposable loopback-only plaintext smoke test is acceptable, not a security demonstration.

## 4. Technology and environment

| Layer | Baseline |
|---|---|
| Shared runtime | Python 3.12; virtual environments; Git |
| Data brokers | Eclipse Mosquitto, MQTT 5.0 |
| MQTT client | Paho MQTT 2.x callback API v2 |
| Control router/client | Crossbar on Ubuntu; Autobahn asyncio on all control clients |
| Validation/config | Pydantic 2.x, PyYAML |
| Control state | SQLite (Python standard library), one coordinator writer |
| SDI/O reconciler | Kubernetes Python client, initial periodic list/reconcile |
| Tests | pytest, pytest-asyncio; scripted multi-host experiments |
| Deployment | K3s on Ubuntu; native Windows processes |

Freeze exact versions after smoke tests; these are compatibility targets, not a tested lockfile. Crossbar can have a separate environment/container if its dependencies differ. FastAPI is not required in the MVP; use WAMP for management. No separate central Mosquitto instance. K3s was previously reported Ready; recheck it and the non-root kubeconfig. Do not commit kubeconfig or credentials. K3s includes a container runtime; an image build tool may still be needed later. Stack4Things may have additional runtime dependencies.

## 5. Repository and module contracts

```text
sdio-federated-iot/
  pyproject.toml                  # packaging; src layout
  requirements/                  # common, domain, management, dev locks
  src/sdio_federated_iot/
    common/
      models.py                  # Observation, RouteEnvelope, Assignment, Ack
      config.py                  # read config and secret refs
      topics.py                  # canonical MQTT topic builders
      errors.py                  # project error identifiers
      logging.py                 # structured events
      clock.py                   # monotonic timing, UTC, test clock
    domain/
      sensor.py                  # scripted vehicle readings
      light.py                   # local phase state machine
      traffic_controller.py      # local + optional upstream input
      mqtt_client.py             # Paho wrapper and thread-to-async queue
      wamp_client.py             # Autobahn connection and RPC wrapper
      agent.py                   # control poll, registration, snapshot
      forwarder.py               # source route install/remove, peer MQTT
      input_mapper.py            # destination authorization and mapping
      request.py                 # one-shot requester CLI
    federation/
      coordinator.py             # WAMP procedure registrations
      registry.py                # inventory and liveness
      policies.py                # default-deny evaluation
      assignments.py             # revisions, install order, leases
      store.py                   # SQLite schema/transactions
    sdio/
      controller.py              # K8s list/reconcile and status
      reconcile.py               # translate desired flow into intent
      bindings.py                # validate/select and compare status
    integrations/stack4things/
      adapter.py                 # verified external observation interface
      mock_adapter.py            # clearly labeled test-only adapter
  configs/
    domain-a.example.yaml
    domain-b.example.yaml
    management.example.yaml
    policies.example.yaml
    mosquitto/                   # listener and ACL templates
    crossbar/                    # router config and role template
  kubernetes/
    crds/ioflow.yaml
    rbac/controller.yaml
    deployments/
    services/
    examples/traffic-b-to-a.yaml
  crossplane/README.md            # gate record before creating real manifests
  tests/unit/
  tests/integration/
  tests/experiments/
  docs/implementation-specification.md
  docs/setup-windows.md
  docs/setup-ubuntu.md
  docs/experiment-protocol.md
  .gitignore
```

Use importable modules and `python -m sdio_federated_iot.domain.sensor --config configs/domain-a.yaml` (other modules use the same CLI convention). These commands become runnable only after the modules and CLI entry points are implemented. Shared config/schema changes must be reviewed by both developers before implementing dependent code.

| Module | Key proposed callable signatures / responsibility |
|---|---|
| `models.py` | Pydantic models; `model_validate_json`, `model_dump_json` |
| `topics.py` | `local_observation(domain, resource)`, `peer_ingress(target, source, uid, revision)`, `local_input(domain, slot)` |
| `sensor.py` | `next_count(profile, tick) -> int`, `build_observation(...) -> Observation` |
| `light.py` | `request_duration(seconds)`, `tick(now) -> Phase`; bounded future phases |
| `traffic_controller.py` | `on_local(obs)`, `on_remote(envelope)`, `on_revoke(uid, revision)`, `decide(now) -> Decision` |
| `agent.py` | `register()`, `poll()`, `apply_assignments(response)`, `report_health()`, `get_snapshot(resource_id)` |
| `forwarder.py` | `install_source(assignment)`, `remove(uid, revision)`, `on_observation(obs)`, `expire(now)` |
| `input_mapper.py` | `install_destination(assignment)`, `accept(topic, envelope, now)`, `revoke(uid, revision)` |
| `registry.py` | `register(domain, inventory)`, `heartbeat(domain, health)`, `discover(requester, selector)` |
| `policies.py` | `can_read(producer, consumer, resource)`, `can_bind(..., slot)` |
| `assignments.py` | `sync_intents(snapshot)`, `poll(domain)`, `ack(domain, ack)`, `sweep(now)` |
| `controller.py` | `list_flows()`, `build_snapshot()`, `sync()`, `patch_status(flow, state)` |

Separate pure logic (policy, timing, validation, phase transitions) from I/O clients. Use dependency injection for clocks and MQTT/WAMP transports so that unit tests do not require three machines.

## 6. Shared configuration and identity

Canonical domain IDs: `intersection-a` and `intersection-b`. Canonical resources: `sensor-a`, `sensor-b`, `controller-a-remote-input`, `controller-b-remote-input`, `light-a`, `light-b`. Slot: `upstream-traffic`. Schema: `traffic.observation.v1`.

Example `configs/domain-a.example.yaml` (no actual passwords):

```yaml
domain_id: intersection-a
sensor_id: sensor-a
controller_id: controller-a
light_id: light-a
remote_input_id: controller-a-remote-input
remote_slot: upstream-traffic
mqtt:
  local_host: 127.0.0.1
  local_port: 1883
  local_credential_ref: LOCAL_MQTT_CREDENTIALS
  peer_advertised_host: intersection-a.lab
  peer_port: 8883
  peer_ca_ref: LAB_CA_PATH
wamp:
  url: wss://sdio-mgmt.lab:8443/ws
  realm: sdio
  authid: intersection-a
  secret_ref: WAMP_SECRET
sensor:
  interval_seconds: 1
  profile: [5, 5, 8, 8, 10, 5]
  max_vehicle_count: 100
  export: false
controller:
  remote_timeout_seconds: 5
  base_green_seconds: 10
  min_green_seconds: 5
  max_green_seconds: 20
  yellow_seconds: 3
  red_seconds: 10
```

B uses analogous IDs, `export: true`, profile `[25, 25, 30, 30, 10, 10]`. Each process receives only the credentials required for its role; the sample `local_credential_ref` represents a role-specific reference resolved at startup, not one shared privileged account. Peer endpoint and peer credential reference are read from a trusted local configuration/allowlist keyed by domain; never accept arbitrary endpoints from a requester. Agent B gets the scoped `peer-b` credential for Broker A. Broker A's advertised endpoint is validated against the coordinator allowlist. Secrets are provisioned out of band, not returned in flow assignments.

`policies.example.yaml`:

```yaml
rules:
  - producer: intersection-b
    consumer: intersection-a
    resource_id: sensor-b
    capability: vehicle-count
    schema: traffic.observation.v1
    target_slot: upstream-traffic
    permissions: [discover, snapshot, stream]
```

Default deny. Local export must also be true. One-shot discovery/snapshot is checked independently of stream enablement. Target domain and input must be registered. A policy edit is an administrative action, not an agent permission. Start with one target slot and at most one active flow for it. Reject conflicting requests with `SlotConflict` rather than silently mixing data. Apply local export changes immediately at the source agent and report them to the coordinator.

## 7. Data plane contract (MQTT)

### 7.1 Topics and permissions

| Purpose | Topic template | Producer → consumer |
|---|---|---|
| Local sensor | `domains/{domain}/resources/{resource}/observations` | Sensor → controller/agent |
| Peer ingress | `domains/{target}/federation/ingress/{source}/{uid}/{revision}` | Authorized source agent → destination agent |
| Stable remote input | `domains/{domain}/controllers/{controller}/inputs/upstream-traffic` | Destination agent → controller |
| Input status | `domains/{domain}/controllers/{controller}/inputs/upstream-traffic/status` | Destination agent → controller |
| Light command | `domains/{domain}/actuators/{light}/commands` | Local controller → light |
| Light state | `domains/{domain}/actuators/{light}/state` | Light → controller/observer |

All observation messages: JSON UTF-8, max 8 KiB in prototype, QoS 1, non-retained, short message expiry where supported. QoS 1 permits duplicates; it is not exactly-once. Use fresh MQTT sessions with zero session expiry for ephemeral data; bound queues and drop stale samples on reconnect. Wait for successful CONNACK/SUBACK before calling a subscription installed. Never subscribe peer ingress as a source observation (loop prevention).

Concrete route for Sensor B to Controller A, example UID `a3c95c21-6ea4-4fa2-b38c-142b78132968`, revision 1:

```text
B local: domains/intersection-b/resources/sensor-b/observations
A ingress: domains/intersection-a/federation/ingress/intersection-b/a3c95c21-6ea4-4fa2-b38c-142b78132968/1
A input: domains/intersection-a/controllers/controller-a/inputs/upstream-traffic
```

The source topic is resolved from registry metadata, not user-provided unrestricted MQTT patterns. UID comes from Kubernetes `metadata.uid`; use actual UUID, not the flow display name. IDs are restricted to lowercase letters, digits, hyphens; reject slashes, `+`, `#`, and malformed IDs. Generate topics centrally using `topics.py`.

### 7.2 Observation envelope

```json
{
  "schema": "traffic.observation.v1",
  "resource_id": "sensor-b",
  "domain_id": "intersection-b",
  "boot_id": "b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce",
  "sequence": 1042,
  "observed_at": "2026-12-15T15:00:00Z",
  "vehicle_count": 25,
  "traffic_density": "HIGH"
}
```

| Field | Validation |
|---|---|
| schema | Literal `traffic.observation.v1` |
| resource_id, domain_id | Match registered resource and assignment |
| boot_id | UUID generated once per sensor process start |
| sequence | Nonnegative increasing integer per boot; reset only on new boot |
| observed_at | UTC timezone-aware RFC3339 timestamp |
| vehicle_count | Strict integer 0–100 in MVP (configurable after schema agreement) |
| traffic_density | `LOW`, `MEDIUM`, `HIGH`; derived: 0–9 / 10–19 / 20–100 |

Peer ingress adds a routing wrapper; never rewrite source timestamps or source identity:

```json
{
  "flow_uid": "a3c95c21-6ea4-4fa2-b38c-142b78132968",
  "assignment_revision": 1,
  "target_domain": "intersection-a",
  "target_slot": "upstream-traffic",
  "observation": {
    "schema": "traffic.observation.v1",
    "resource_id": "sensor-b",
    "domain_id": "intersection-b",
    "boot_id": "b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce",
    "sequence": 1042,
    "observed_at": "2026-12-15T15:00:00Z",
    "vehicle_count": 25,
    "traffic_density": "HIGH"
  }
}
```

Destination mapper checks exact topic, active assignment revision, unexpired lease, target, schema, resource, source domain, sensor age and deduplication before publishing to local input. Deduplicate within each route revision by `(resource_id, boot_id, sequence)`, retaining a bounded high-water mark per recent boot. Reject older/equal sequence for the same boot. Source agent also validates local observations before forwarding. Compare source UTC age only with verified synchronized clocks; reject observations older than 5 seconds or >1 second in the future (lab tolerance, record measured skew). If clocks cannot be synchronized, do not claim source freshness/one-way latency; use reception timeout only in an explicitly labeled degraded lab mode or fix clocks before E3/E4 acceptance.

Local input carries the validated wrapper unchanged. Status messages are non-retained, e.g. `{"flow_uid":"...","assignment_revision":1,"active":false,"reason":"Revoked"}`. Controller A resets remote state for matching revoked revision; if status is missed, a 5-second local monotonic timeout still clears it. Agent restart discards cached assignments and must fetch fresh authorization before mapping. Controller restart starts local-only until a fresh valid input arrives. No remote traffic-light commands.

### 7.3 Source forwarder pseudocode

```python
# B: local MQTT callback enqueues; processing loop owns route state.
async def on_observation(obs):
    validate_local(obs)
    for route in active_source_routes_for(obs.resource_id):
        if not route.is_unexpired(monotonic()) or not local_export_allowed(obs):
            continue
        if not is_fresh(obs) or not route.peer_client.is_connected():
            continue
        envelope = wrap(obs, route.uid, route.revision, route.target)
        route.peer_client.publish(route.ingress_topic, envelope,
                                  qos=1, retain=False)
```

Agent B establishes peer MQTT only from a validated source assignment. On expiry/removal stop publishing, unsubscribe unused local forwarding callbacks and discard pending peer work. Use a short expiry property and a bounded queue so reconnect cannot replay long-expired samples. Agent A does not use incoming envelope alone as proof of authorization.

### 7.4 Local traffic application

Sensor generates one scripted observation per second with UTC timestamp, boot UUID and sequence. Controller always subscribes to local observation and stable upstream input/status. When remote input is fresh, compute a simple illustrative next-green target: `clamp(10 + floor(local_count/5) + floor(remote_count/5), 5, 20)` seconds; when absent use remote_count=0. If local sensor is missing, use configured fixed timing. Use counts as synthetic signals, not measured traffic predictions. Light accepts only a requested next-green duration from its local controller (never immediate forced phase); runs `GREEN → YELLOW → RED → GREEN` with configured minimum durations and monotonic clock. For MVP a single simulated approach per intersection is enough; not a conflict-safe physical intersection controller. Log `LOCAL_ONLY` / `LOCAL_PLUS_REMOTE`, desired next duration and actual phase independently.

## 8. Control plane contract (WAMP)

Crossbar is a router; it does not implement resource discovery or `requestForward` for us. The Python coordinator registers procedures in realm `sdio`. Agent procedures and coordinator procedures are distinct. Prefer assignment **polling via RPC** (every 1 s) over unsolicited push in MVP: reconnect and lost events are handled by returning a full authoritative assignment set. This still implements the reference request-forward semantics. Optional events are diagnostic only. Use separate authenticated roles for A, B and reconciler, default-deny URI permissions. Use per-domain exact URIs so the authenticated route itself establishes domain identity; do not trust a domain ID supplied in the payload. Central coordinator wrappers bind a domain at registration time. Configure/verify authentication (e.g. WAMP-CRA with WSS or Cryptosign) and role permissions on the chosen Crossbar release.

For readability, `{d}` below is an exact registered URI segment `a` or `b` mapped to canonical `intersection-a`/`intersection-b`. Procedure arguments are one JSON-compatible dict; results are dicts; errors use project WAMP URIs. Call and register using Autobahn, not raw WebSocket JSON.

| WAMP procedure | Registered by | Allowed caller | Contract |
|---|---|---|---|
| `sdio.domain.{d}.register` | Coordinator | Agent d | Replace own inventory, start new agent session |
| `sdio.domain.{d}.poll` | Coordinator | Agent d | Renew heartbeat, report sensor/route health, return full assignments |
| `sdio.domain.{d}.ack` | Coordinator | Agent d | Confirm install/remove for exact UID/revision/session |
| `sdio.domain.{d}.discover` | Coordinator | Agent d | Return only authorized compatible resources |
| `sdio.domain.{d}.snapshot` | Coordinator | Agent d | Check policy; request fresh sample from producer agent |
| `sdio.agent.{d}.read_local` | Agent d | Coordinator | Return cached fresh local observation, not an open-ended subscription |
| `sdio.controller.sync` | Coordinator | Reconciler | Full desired set + controller session/request ID; atomically update intents and return observed states |

No broad domain `register`, publish or subscribe permissions. Coordinator may register its RPCs and call `sdio.agent.a.read_local` / `.b.read_local`; agents may register only their own read procedure. Reconciler may call only `sdio.controller.sync`. Scope diagnostic role separately if needed. Bind RPC timeouts and never block the WAMP event loop waiting on MQTT network callbacks.

### 8.1 Registration and discovery payloads

```json
{
  "agent_instance": "ba5a89cf-5e1b-4745-a42c-bb6b31db48ca",
  "resources": [
    {"id":"sensor-b","kind":"sensor","capability":"vehicle-count",
     "schema":"traffic.observation.v1","export":true},
    {"id":"controller-b-remote-input","kind":"controller-input",
     "capability":"vehicle-count","schema":"traffic.observation.v1",
     "slot":"upstream-traffic","export":false}
  ]
}
```

Response: `{"session_id":"<server-issued UUID>","poll_interval_seconds":1}`. Only one active session per domain. New authenticated registration invalidates old session, clears ACKs and triggers reinstallation if required. Old-session polls/ACKs are rejected. Agent's reported inventory is checked against approved configuration; unknown kinds, invalid schema/IDs or unapproved exports fail validation. Resource identity is `(domain_id, resource_id)`.

Discovery argument: `{"session_id":"...","source_domain":"intersection-b","capability":"vehicle-count","schema":"traffic.observation.v1"}`. Return `{"resources":[{"domain_id":"intersection-b","resource_id":"sensor-b","capability":"vehicle-count","schema":"traffic.observation.v1","available":true}]}` or empty list. Do not disclose private host details or denied resources. Distinguish domain liveness from sensor freshness.

Snapshot argument includes session ID, `source_domain`, `resource_id`, and `request_id`. Coordinator authorizes, calls source `read_local` with resource ID and request ID, validates freshness, returns `{"request_id":"...","observation":{...}}`. Timeout after a bounded RPC attempt (e.g. 2 s per call), no implicit continuous binding, no forwarding assignment created. Agent B continuously observes its own local sensor for cache/health; no sensor payload uploaded during ordinary health polling. Snapshot requester is a CLI that talks to its local agent through an authenticated local mechanism: MVP `request.py` publishes to a local MQTT request topic and listens for a correlated response; Agent A alone calls WAMP.

Local query topics: `domains/{domain}/requests/snapshot` and `domains/{domain}/responses/snapshot/{request_id}`. Authorize requester locally, validate UUID, non-retained, QoS 1, one response per request (deduplicate request ID for a bounded window). Request payload `{"request_id":"<UUID>","source_domain":"intersection-b","capability":"vehicle-count","schema":"traffic.observation.v1"}`. Agent performs discovery, chooses compatible source and reads snapshot; response is observation or project error. This gives the reference-style requester → local broker → coordinator path. A separate local requester credential may publish the request and read only response topics; no traffic controller inputs are modified.

### 8.2 Poll and acknowledgement

Poll request:

```json
{
  "session_id":"<server-issued UUID>",
  "sensor_health":[{"resource_id":"sensor-b","fresh":true,"last_sample_age_ms":150,"export":true}],
  "route_health":[{"uid":"<flow UID>","revision":1,"role":"source","connected":true,"forwarded_count":42}]
}
```

Destination reports `accepted_count` and `last_valid_sample_age_ms` instead. Ages use the agent's own monotonic clock, not the coordinator's clock; coordinator advances them by elapsed time since receipt. Agent health is cooperative observed evidence, not proof against malicious agents. First poll may contain empty route health. Successful poll itself is the domain heartbeat. Registry considers session unavailable after 6 seconds without a valid poll. Source sensor freshness can fail even while the agent remains online.

Assignment response (isolated profile example, destination role; full snapshot, not a patch):

```json
{
  "session_id":"<server-issued UUID>",
  "assignments":[{
    "uid":"a3c95c21-6ea4-4fa2-b38c-142b78132968",
    "generation":1,
    "revision":1,
    "role":"destination",
    "source_domain":"intersection-b",
    "source_resource":"sensor-b",
    "target_domain":"intersection-a",
    "target_slot":"upstream-traffic",
    "schema":"traffic.observation.v1",
    "source_topic":"domains/intersection-b/resources/sensor-b/observations",
    "peer_endpoint":{"host":"intersection-a.lab","port":8883},
    "ingress_topic":"domains/intersection-a/federation/ingress/intersection-b/a3c95c21-6ea4-4fa2-b38c-142b78132968/1",
    "max_age_seconds":5,
    "lease_seconds":9
  }]
}
```

Fields `uid` and `revision` identify an effective route. `generation` is the Kubernetes desired-state version, not a forwarding epoch. Source role uses the same route values; the destination role installs an ingress allowlist and mapping. No credentials in payload. On a successful authoritative poll, remove previously active routes missing from the response; a timeout/error is NOT an authoritative empty response. Same-revision renewal extends lease without resubscribing. Apply only the current authenticated session's responses, with one poll in flight; on reconnect discard old in-flight responses.

ACK example: `{"session_id":"...","uid":"...","revision":1,"role":"destination","operation":"install","result":"ok","reason":null}`. Install ACK only after validated local subscription/peer connection as appropriate. Removal ACK means no further forwarding/acceptance for that route, not merely receipt of command. ACK retries are idempotent. Return errors such as `sdio.error.invalid`, `.denied`, `.unavailable`, `.stale_session`, `.stale_revision`, `.slot_conflict`, `.timeout`; do not include secret or denied resource details. A stale ACK cannot change current readiness.

### 8.3 Concurrency implementation rule

Use one asyncio event loop for WAMP and assignment state. Paho network loops run in their own threads; callbacks hand immutable payloads to a bounded asyncio queue using `loop.call_soon_threadsafe`. Queue-full policy drops stale/oldest observations and logs a counter. Do not mutate route state from MQTT callback threads. Await MQTT connection/subscription acknowledgments via futures completed on the asyncio loop, or isolate blocking waits with a worker thread and timeout. Kubernetes synchronous calls likewise must not block a WAMP loop. Use a single logical coordinator writer and SQLite transactions, not multiple independent processes writing route revisions.

## 9. Coordinator state, persistence and reconciliation

### 9.1 SQLite ownership

SQLite is the coordinator's durable record, not another desired-state API. Persist revision allocation, last resolved route and audit state. Policies are read from administrator configuration; Kubernetes owns continuous intent. Domain agents own observed inventories/health. SQLite lives on a persistent Ubuntu volume (one coordinator replica). Do not persist a monotonic timestamp as a usable deadline across restarts.

Suggested schema (JSON fields are validated by the application before commit):

```sql
CREATE TABLE domains (
  domain_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  agent_instance TEXT NOT NULL,
  inventory_json TEXT NOT NULL,
  last_seen_utc TEXT NOT NULL
);
CREATE TABLE resources (
  domain_id TEXT NOT NULL REFERENCES domains(domain_id),
  resource_id TEXT NOT NULL,
  metadata_json TEXT NOT NULL,
  health_json TEXT NOT NULL,
  PRIMARY KEY (domain_id, resource_id)
);
CREATE TABLE flows (
  uid TEXT PRIMARY KEY,
  namespace TEXT NOT NULL,
  name TEXT NOT NULL,
  generation INTEGER NOT NULL,
  revision INTEGER NOT NULL CHECK (revision >= 0),
  phase TEXT NOT NULL,
  desired_json TEXT NOT NULL,
  binding_json TEXT,
  reason TEXT,
  updated_utc TEXT NOT NULL
);
CREATE TABLE acknowledgments (
  flow_uid TEXT NOT NULL REFERENCES flows(uid),
  revision INTEGER NOT NULL,
  domain_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  operation TEXT NOT NULL,
  result TEXT NOT NULL,
  updated_utc TEXT NOT NULL,
  PRIMARY KEY (flow_uid, revision, domain_id, operation)
);
```

Enable foreign keys. Keep an in-memory lease table keyed by UID/revision/domain, current sessions and monotonic last-seen values. Persist tombstones (rows with disabled/deleted state) for the exam; UIDs are never reused. Use transactions to allocate a new revision and clear incompatible ACKs. Persist before exposing a route. On coordinator restart, mark cached domains/flows unverified; require new agent registration and a fresh Kubernetes intent sync, increment revisions before reactivating old routes. Wait a conservative full assignment TTL after restart if unable to prove old leases were revoked before declaring cleanup complete. If DB is lost, fail closed; restore the DB or perform an explicit reset of all agents and old flow UIDs before reactivation. Never restart revisions at 1 for an existing UID while agents may still accept old messages.

### 9.2 Reconciler input and coordinator output

The Kubernetes controller is a single writer of desired flow snapshots. Start with a periodic list every 2 seconds; add watch plus periodic resync later if desired. A failed list is not an empty desired set. Before offering a live flow, persist the cleanup finalizer in Kubernetes. Include deleting resources as disabled until cleanup completes. Full successful sync can revoke intents omitted from the list; scope all reads to the dedicated `sdio-system` namespace.

`sdio.controller.sync` input, example:

```json
{
  "controller_instance":"<UUID per controller process>",
  "request_id":"<UUID per successful list/sync attempt>",
  "flows":[{
    "uid":"a3c95c21-6ea4-4fa2-b38c-142b78132968",
    "namespace":"sdio-system",
    "name":"traffic-b-to-a",
    "generation":1,
    "deleting":false,
    "spec":{
      "enabled":true,
      "source":{"domainRef":"intersection-b","capability":"vehicle-count","schema":"traffic.observation.v1"},
      "target":{"domainRef":"intersection-a","resourceRef":"controller-a-remote-input","input":"upstream-traffic"},
      "delivery":{"maxAgeSeconds":5},
      "failurePolicy":"LocalOnly"
    }
  }]
}
```

Return `{"states":[{"uid":"...","observedGeneration":1,"assignmentRevision":1,"phase":"Ready","reason":"Configured","configured":true,"dataFresh":true,"boundSource":"intersection-b/sensor-b","cleanupComplete":false}]}`. Include states for deleting items until controller finalizes. `observedGeneration` means the coordinator has processed that spec version, not that data delivery succeeded. The reconciler patches only `.status` for that same current UID/generation (re-read on conflict); do not overwrite `spec`. On control transport failure, log unavailable and set management-unreachable condition if K8s is reachable; do not fabricate endpoint state.

Authenticate the dedicated reconciler. Serialize sync calls, enforce one controller instance at a time (one replica, Recreate deployment strategy), and reject old generations or conflicting content for the same generation. Deletion is a separate flag and can occur without a generation change. A duplicate request ID is idempotent and must not extend authorization from an old snapshot; only a new successful K8s read/sync renews the intent lease. On coordinator timeout/reconnect, re-read Kubernetes rather than replaying obsolete desired-state snapshots. This is a lab single-writer assumption, not a distributed consensus protocol.

### 9.3 Lifecycle algorithm

```text
New / changed IOFlow
  -> validate spec, target slot and schema
  -> resolve approved healthy source; validate local export + stream policy
  -> check target availability and slot uniqueness
  -> persist route revision and install destination assignment first
  -> wait for destination install ACK for current revision/session
  -> offer source assignment; wait for its install ACK
  -> Ready (both endpoints configured)
  -> DataFresh=True only after destination accepts a valid sample

Disable / delete / revoke policy / incompatible rebind
  -> stop renewing old revision and remove it from authoritative polls
  -> source stops forwarding; destination invalidates old revision and clears input
  -> wait for removal ACKs or conservative old-lease expiry
  -> Disabled or select a new route revision

Sensor silence / agent loss / peer failure
  -> Degraded if previously active, otherwise Pending
  -> stop granting unusable route; withdraw old revision when dependency invalid
  -> upon recovery, validate and install a fresh revision
```

Keep the current binding if still eligible; select a deterministic source (sort matching resource IDs) only if unbound. For slot conflicts, retain the already authorized healthy binding; for simultaneous new contenders use sorted UID order and mark the others `Denied/SlotConflict`. Do not issue overlapping revisions for the same slot. A source must never receive a grant until a destination ACK is current and its lease remains valid. Cap source grant by destination's conservative lease expiry (coordinator may conservatively subtract the RPC timeout from its estimate of endpoint expiry). Both endpoints still independently enforce local expiry. When the destination drops an old revision, it must never accept it merely because a peer reconnects.

| Phase | Meaning |
|---|---|
| `Pending` | Source, target or dependency not yet available |
| `Installing` | Authorized route selected; endpoint installation incomplete |
| `Ready` | Both current-revision endpoint ACKs received and sessions healthy; freshness separate |
| `Degraded` | Previously usable flow no longer delivering fresh data or dependency lost |
| `Denied` | Export, federation policy or slot conflict rejects binding |
| `Invalid` | Incompatible or invalid desired configuration |
| `Disabled` | No active route remains; cleanup acknowledged or expiry bound passed |

Use reason codes (`SourceSilent`, `PeerDisconnected`, `DestinationUnavailable`, `PolicyDenied`, `ManagementUnavailable`, `CleanupPending`, etc.). No central relay ACK exists in this design. If both endpoints ACK but no observation arrives within the configured initial freshness window, mark `DataFresh=False` and degrade; avoid busy reinstall loops for a healthy configured route awaiting its first sample. Retry failed installations with bounded backoff (1, 2, 4, up to 8 s) and reset on dependency change. Reconcile never sends a remote actuator command.

### 9.4 Generation, revision and expiry

- `metadata.generation`: desired spec version from Kubernetes. A sensor failure or reconnect may occur without a spec edit.
- `assignment_revision`: durable per-flow increasing version allocated by coordinator for a new effective route or a reinstallation after invalidation. Renewing a healthy identical route keeps its revision. Store the Kubernetes generation with the effective route.
- `session_id`: current authenticated registration of an agent. ACKs from other sessions do not count.
- Revocation: no new grant for old revision after coordinator observes revoke. Invalidate locally on authoritative assignment removal or lease expiry. No permanent authorization from a cached assignment.

| Parameter | Proposed initial value |
|---|---:|
| Sensor publish interval | 1 s |
| Agent poll / heartbeat interval | 1 s |
| RPC attempt timeout | 2 s |
| Domain liveness timeout | 6 s |
| Kubernetes sync interval | 2 s |
| Desired intent validity after fresh sync | 10 s |
| Maximum agent assignment lease | 10 s |
| Maximum source observation age | 5 s |
| Consumer reception timeout | 5 s |

Implement lease grants with `lease_seconds = max(0, min(10, remaining_intent_validity, remaining_destination_validity_if_source, remaining_proof_if_integrated))`, rounding down conservatively. Omit inapplicable terms. In integrated runs use remaining board proof from §12 for both roles. Agents use `poll_request_started_monotonic + lease_seconds` as local deadline (not reply arrival + lease); discard late responses that would already be expired. Do not refresh deadlines from an ACK or data message. Coordinator records an upper bound on the expiry of every granted assignment (grant time + lease duration) for cleanup, independent of whether the reply arrives. Source/destination lifetimes can differ; receiver always checks its own deadline. Stop granting if no fresh Kubernetes sync, even if Crossbar and coordinator are still running. All expiry timers must run independently of WAMP connectivity.

A successful disable normally removes the route at the next poll. When disconnected, old assignments expire within the last granted lease. Cleanup bound is measured **from the coordinator observing revocation** (plus list/sync delay from `kubectl` submission); target is no new accepted remote samples after 10 s + scheduling tolerance from that point. Controller clears on local revoke notification or within 5 s of its last accepted sample; if notification is lost the worst-case local-only transition may be 10 + 5 s after observed revocation. These are engineering targets, not hard real-time guarantees. A continuously available sensor can still be forwarded briefly during a control outage; the experiment must record this rather than claim immediate interruption. If a valid assignment expires during a brief outage, subsequent renewal requires fresh installation with a new revision.

## 10. Kubernetes interface

The CRD is project-owned and independent of Crossplane managed resources. Install one namespaced kind, `IOFlow`. Save this initial manifest as `kubernetes/crds/ioflow.yaml` when implementing. Status schema below is intentionally minimal but typed.

```yaml
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: ioflows.sdio.example.org
spec:
  group: sdio.example.org
  scope: Namespaced
  names:
    plural: ioflows
    singular: ioflow
    kind: IOFlow
    shortNames: [iof]
  versions:
    - name: v1alpha1
      served: true
      storage: true
      subresources:
        status: {}
      additionalPrinterColumns:
        - name: Phase
          type: string
          jsonPath: .status.phase
        - name: Revision
          type: integer
          jsonPath: .status.assignmentRevision
        - name: Fresh
          type: boolean
          jsonPath: .status.dataFresh
      schema:
        openAPIV3Schema:
          type: object
          required: [spec]
          properties:
            spec:
              type: object
              required: [enabled, source, target, delivery, failurePolicy]
              properties:
                enabled:
                  type: boolean
                source:
                  type: object
                  required: [domainRef, capability, schema]
                  properties:
                    domainRef: {type: string, enum: [intersection-a, intersection-b]}
                    capability: {type: string, enum: [vehicle-count]}
                    schema: {type: string, enum: [traffic.observation.v1]}
                    resourceRef: {type: string, minLength: 1}
                target:
                  type: object
                  required: [domainRef, resourceRef, input]
                  properties:
                    domainRef: {type: string, enum: [intersection-a, intersection-b]}
                    resourceRef: {type: string, minLength: 1}
                    input: {type: string, enum: [upstream-traffic]}
                delivery:
                  type: object
                  required: [maxAgeSeconds]
                  properties:
                    maxAgeSeconds: {type: integer, minimum: 1, maximum: 5}
                failurePolicy: {type: string, enum: [LocalOnly]}
            status:
              type: object
              properties:
                observedGeneration: {type: integer, minimum: 0, format: int64}
                assignmentRevision: {type: integer, minimum: 0, format: int64}
                phase:
                  type: string
                  enum: [Pending, Installing, Ready, Degraded, Denied, Invalid, Disabled]
                reason: {type: string}
                boundSource: {type: string}
                configured: {type: boolean}
                dataFresh: {type: boolean}
                cleanupComplete: {type: boolean}
                lastTransitionTime: {type: string, format: date-time}
                lastSampleTime: {type: string, format: date-time}
```

The reconciler must still validate semantics: distinct producer/consumer domains, registered input, authorized capability, source health, target slot conflict, valid IDs. Optional source resourceRef pins a particular source; absent means resolve by capability. `maxAgeSeconds` controls strict source freshness; controller's separate reception timeout is at most 5 s. `configured` and `dataFresh` are distinct so a configured but silent route cannot appear as a successful data-delivery test.

Example `kubernetes/examples/traffic-b-to-a.yaml`:

```yaml
apiVersion: sdio.example.org/v1alpha1
kind: IOFlow
metadata:
  name: traffic-b-to-a
  namespace: sdio-system
spec:
  enabled: true
  source:
    domainRef: intersection-b
    capability: vehicle-count
    schema: traffic.observation.v1
  target:
    domainRef: intersection-a
    resourceRef: controller-a-remote-input
    input: upstream-traffic
  delivery:
    maxAgeSeconds: 5
  failurePolicy: LocalOnly
```

Service account and least-privilege RBAC (namespace must exist first):

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: sdio-controller
  namespace: sdio-system
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: sdio-controller
  namespace: sdio-system
rules:
  - apiGroups: [sdio.example.org]
    resources: [ioflows]
    verbs: [get, list, watch, patch, update]
  - apiGroups: [sdio.example.org]
    resources: [ioflows/status, ioflows/finalizers]
    verbs: [get, patch, update]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: sdio-controller
  namespace: sdio-system
subjects:
  - kind: ServiceAccount
    name: sdio-controller
    namespace: sdio-system
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: sdio-controller
```

Use `sdio.example.org/forwarding-cleanup` finalizer. Add it before granting any route. Deleting resource stays in list until cleanup ACKs or documented expiry bound; then remove only this finalizer, not others. Handle optimistic concurrency and 409 retries. Do not manually remove a finalizer merely to hide a cleanup failure. If controller or coordinator is down, deletion can remain pending; endpoint leases still protect actual delivery. In dev, use local kubeconfig only on Ubuntu; final in-cluster controller uses service account. Separate administrative credentials from component identities.

After implementing controller/coordinator, intended commands:

```bash
kubectl create namespace sdio-system --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f kubernetes/crds/ioflow.yaml
kubectl wait --for=condition=Established crd/ioflows.sdio.example.org --timeout=60s
kubectl apply -f kubernetes/rbac/controller.yaml
kubectl apply -f kubernetes/examples/traffic-b-to-a.yaml
kubectl -n sdio-system get ioflows -w
kubectl -n sdio-system get ioflow traffic-b-to-a -o yaml
kubectl -n sdio-system patch ioflow traffic-b-to-a --type=merge -p '{"spec":{"enabled":false}}'
kubectl -n sdio-system delete ioflow traffic-b-to-a --wait=false
```

Applying the CRD and object alone cannot establish a route; the running reconciler and agents are required. The sample YAML is an initial coding contract, not cluster-validated in this document.

## 11. Security and isolation contract

### 11.1 MQTT minimum role matrix

| Identity at Broker A | Read | Write |
|---|---|---|
| `sensor-a` | none | its exact local observation topic |
| `controller-a` | local observation, local upstream input/status, light state | its exact light command topic |
| `light-a` | its own command topic | its state topic |
| `agent-a` | local observation, authorized peer ingress prefix, snapshot requests | stable input/status, snapshot responses |
| `requester-a` | snapshot response prefix | snapshot request topic |
| `peer-b` | none | `domains/intersection-a/federation/ingress/intersection-b/#` only |

Same local role separation at B; B need not expose a peer listener. Default-deny on all other topics. Example ACL lines for A, conceptual ACL file syntax (choose the supported ACL mechanism for the installed Mosquitto release):

```text
user peer-b
topic write domains/intersection-a/federation/ingress/intersection-b/#

user agent-a
topic read domains/intersection-a/resources/sensor-a/observations
topic read domains/intersection-a/federation/ingress/intersection-b/#
topic read domains/intersection-a/requests/snapshot
topic write domains/intersection-a/controllers/controller-a/inputs/upstream-traffic
topic write domains/intersection-a/controllers/controller-a/inputs/upstream-traffic/status
topic write domains/intersection-a/responses/snapshot/#
```

Complete all local-role ACLs before running E1. Static broker ACLs enforce isolation at peer/domain and topic-prefix level; **they do not guarantee per-flow ingress authorization**. The trusted destination agent enforces exact flow UID/revision, lease and schema and is the only publisher allowed on stable input topics. A revoked or unauthorized ingress message might reach that validation boundary but must never become an accepted application input. Test both. If the professor requires broker-enforced exact per-flow access, add a verified dynamic-security ACL integration and test runtime revocation, rather than overstating static ACLs. Mosquitto 2.1 docs recommend newer plugin-based alternatives to older per-listener settings; pin and test the chosen config syntax.

Protect peer credentials with TLS and scoped permissions; firewall allows only B's LAN address to A's peer listener. Configure per-listener authentication if supported, ensure local roles cannot be reused remotely, no anonymous access. Verify server certificate and hostname; never disable TLS checking for the final demo. Use disposable isolated test identities in smoke tests. Clear old sessions and don't retain observations. Use size limits, queue bounds and rate limits suitable for the 1 Hz workload.

### 11.2 WAMP and trust model

One project realm, distinct authenticated roles and exact URI permissions as §8. Windows agents cannot call controller sync or impersonate another domain's URI. Do not put an arbitrary caller-supplied domain identity into authorization decisions. Router config is validated with the actual installed Crossbar version; prove allowed/denied call behavior. Protect WAMP with TLS and no anonymous production role. K8s API not exposed to Windows. Secrets in local protected files/env injection or Kubernetes Secrets, never logs or Git. Rotate sample credentials. Project assumes cooperative trusted agents and honest simulated sensors; ACLs defend against unauthorized topic use and accidental misrouting, not compromised authorized endpoint software or fabricated vehicle counts. No public-internet exposure.

## 12. Stack4Things and Crossplane integration gate

### 12.1 Reuse and verify the provider

Treat the [device controller at 5653cbc](https://github.com/MDSLab/S4T_auto_deploy_4Kubernetes/blob/5653cbc3db5e7075814831a1fff14ffbf090d940/crossplane-provider/internal/controller/device/device.go) as a candidate from the supplied source review. It reports GetBoardDetail, CreateBoard, PatchBoard and DeleteBoard. The example README alone cannot establish runtime behaviour. Check the actual release, CRD schemas, provider package digest, endpoint settings, authentication, external-ID persistence and deletion policy. Do not invent a Kubernetes kind or assume the checked-out source matches the installed image. Inspect [deployment material](https://github.com/MDSLab/S4T_auto_deploy_4Kubernetes/tree/main/stack4things-improved) for prerequisites and existing UI coverage. Verify supported versions on WSL2 before assigning ports. Keep kubeconfig and service secrets private.

1. In a disposable scope provision one virtual board through the pinned provider. Record the managed object UID, relevant conditions, external ID and the same ID in authenticated IoTronic output. Record how each identifier was obtained.
2. Connect Lightning-Rod using the supported onboarding flow. Confirm its board identity and live status independently. A board provisioned on WSL2 may represent Windows B in this lab. It does not collect the Windows observations or prove their physical origin.
3. Restart the provider and repeat observation. A changed identity or duplicate board fails the restart test. Test a reversible supported change if available. Report an observation-only run separately from provisioning. A mock, direct API call alone or running pod cannot pass R09.
4. Execute the binding experiment below before teardown. Revoke the flow, verify both roles removed or expired, remove the mapping and clean up only disposable resources using the verified lifecycle policy. Check for orphans. Removing an IOFlow must never delete the board.

### 12.2 Identity and admission contract

Two explicit test profiles are proposed. **Isolated** exercises R01–R08 with synthetic agents. **Integrated** requires R09–R10. Select the profile at management startup and include it in evidence. Never silently downgrade on provider failure. This mapping is operator configuration, outside the IOFlow CRD and outside agent-supplied inventory.

```yaml
# Project configuration example only. Replace identifiers with observed values.
profile: integrated
boardMappings:
  - domainId: intersection-b
    resourceId: sensor-b
    providerScope: lab
    managedUid: "<observed Kubernetes managed-resource UID>"
    externalBoardId: "<observed IoTronic board ID>"
```

The operator owns the association. The coordinator joins the authenticated registration key to this exact record. Reject duplicate keys and ambiguous mappings. The provider owns infrastructure reconciliation. A read-only adapter compares the managed UID, observed external ID and authenticated board identity in the configured scope. Require a live board and current provider evidence. A board name or Ready condition alone is insufficient. Neither a matching identity nor an active session overrides the allowlist.

Proposed lab defaults: refresh verification every 2 s, expire after 6 s of local monotonic time since the last successful check. These are engineering choices, independent of the 5 s observation age and 10 s maximum route lease. Do not refresh evidence on timeout. A definite mismatch, offline result or removed mapping invalidates it immediately. On restart discard cached proof. Never make a provider request inside the MQTT forwarding path.

Before discovery disclosure, snapshot access, initial binding and every grant renewal, check policy and source eligibility. An unknown source is ineligible. For a new flow report Pending while awaiting evidence, Denied for explicit policy refusal and Invalid for malformed configuration. A previously active flow losing proof becomes Degraded with a sanitized reason. Stop renewals, issue removals on reachable sessions and let unreachable grants expire. Cap each new role lease from §9 by the remaining verification lifetime, rounded down to whole seconds. A zero result means no grant. A remote reading can time out earlier. Control loss cannot guarantee immediate revocation.

A change to the association, including a different managed UID for the same board name, retires the old route. Commit a new revision before reinstalling, even if the IOFlow generation is unchanged. Persist the admitted identity tuple with the coordinator-owned binding in SQLite. A matching renewal keeps its revision. After removal or restart require fresh proof, a valid session and destination ACK before granting the source. Never replay a stale ACK. Keep wire examples in §§7–10 unchanged. Snapshot replies cannot activate a stream.

### 12.3 Evidence and acceptance

| Run | Action | Evidence required |
|---|---|---|
| R09 | Provision, connect and restart one disposable board | Same scoped external ID on both sides, one board after restart, lifecycle and cleanup log |
| R10a | Submit the flow with an incorrect mapping, then correct it | No delivery before verification. Trace managed UID → board ID → resource key → flow UID/revision → A ACK → B ACK → accepted sequence at A |
| R10b | Remove mapping or disconnect the virtual board while B still samples | Record detection, grant cutoff, last acceptance and local fallback. No new grants based on expired evidence |
| R10c | Restore proof, then explicitly revoke | Verify ordered recovery, reject old messages after rebinding, confirm both local loops continue. Board survives flow deletion |
| R10d | Stop project management separately from the peer LAN | Use endpoint evidence for expiry. Repeat with WSL2 stopped and identify the additional services lost |

For each run capture the profile, versions, initial conditions, fault time, expected bound, observed outcome and sanitized evidence. Compare manual setup and declarative setup with the same starting inventory and permissions. Count operator actions, errors and elapsed time to first accepted sample. Report setup costs separately. Repeat each case, disclose sample count and failures, and use same-clock intervals or measured clock skew. No performance gain is presumed.

















## 13. Development runbook and build order

### Gate 0 — establish actual network reachability

Do this before choosing direct forwarding irrevocably. Use an isolated private LAN with stable addresses (not a public campus network). Use the WSL2 reachability checks in the Ubuntu guide. Distinguish mirrored networking from NAT. On both Windows PCs run `ipconfig`; on Ubuntu run `ip -br address` and `ip route`. Record real host names, interface addresses and subnet. From PC2 to PC1, temporarily test a TCP listener before setting up MQTT. For example, on PC1 in PowerShell with Python installed:

```powershell
python -c "import socket; s=socket.socket(); s.bind(('0.0.0.0',1884)); s.listen(1); c,a=s.accept(); print(a); c.close(); s.close()"
```

In another PowerShell window on PC2:

```powershell
Test-NetConnection -ComputerName <PC1-LAN-IP> -Port 1884
```

Substitute actual IPs; do not type angle-bracket placeholders literally. The listener exits after one connection. If needed, allow only the other PC's private LAN IP to this temporary port using the Windows firewall and remove that rule after the test. Do not disable the firewall. Repeat a temporary TCP listener test on Ubuntu, separately from both PCs (e.g. port 8443 when not occupied). Repeat with actual broker/WAMP ports after installing them. Ping alone does not establish application connectivity. If hotspot isolation blocks B → A, fix the LAN. If WSL2 NAT blocks WAMP, verify scoped forwarding separately. A relay would be a different experiment. Do not switch data paths invisibly during evaluation.

### Gate 1 — shared repository and environment

On each machine clone the same Git repository; if the Ubuntu folder already exists, initialize or connect it carefully rather than overwriting work. Use a single shared branch for contracts, then separate feature branches. Ignore `.venv/`, local configs, credentials, certificates' private keys, kubeconfigs, SQLite files, caches and raw logs containing secrets. Store sanitized experiment logs separately from private runtime logs.

Windows (PowerShell; after installing Python 3.12 and Git):

```powershell
py -3.12 --version
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install paho-mqtt pydantic pyyaml autobahn pytest pytest-asyncio
```

Ubuntu (after confirming installed runtime supports Python 3.12; install an appropriate supported runtime if absent):

```bash
python3.12 --version
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install autobahn pydantic pyyaml kubernetes pytest pytest-asyncio
kubectl get nodes
kubectl get pods -A
```

These are bootstrap dependency commands, not exact version pins. Verify imports, then generate reviewed, platform-appropriate dependency locks. Install Crossbar separately according to its chosen release instructions; confirm it starts and validates a minimal router configuration. Install Mosquitto via its Windows installer on both PCs. Use official docs [S4–S8]. Do not install Crossbar on Windows, nor a third MQTT broker on Ubuntu. If Stack4Things is deployed later and provides its own Crossbar, keep its internal router/realm separate from our project router by default.

### Gate 2 — standalone transport smoke tests

1. On each Windows PC, start Mosquitto with the loopback listener and correct credentials. Run its subscribe and publish CLI tools against `127.0.0.1:1883` using temporary credentials; verify an exact test topic and then the negative ACL test. Avoid putting permanent secrets on command lines. On B, also test the TLS connection to A's peer listener with its scoped identity; verify that peer publication to a permitted ingress prefix succeeds while direct write to A's stable input or light commands is rejected. Test subscriber access with a local authorized identity.
2. On Ubuntu, configure one project Crossbar realm `sdio`, WSS listener, A/B/reconciler/coordinator identities and exact URI permissions. Use a tiny coordinator RPC and an Autobahn client on each Windows machine to prove successful call and correct denied-call behavior. Record versions and WSS certificate identity. The actual federation RPCs are built in M3.
3. Do not proceed to declarative flow logic until both transport tests succeed. Run Stack4Things/provider Gate §12 in parallel; it need not block the standalone simulators.

### Milestones and work allocation (two developers, three logical machines)

| Milestone | Workstream A: Windows domains/shared modules | Workstream B: Ubuntu/management | Exit condition |
|---|---|---|---|
| M0 — environment | Verify PC1↔PC2 reachability, install local brokers, lock dependencies | Verify K3s, WAMP reachability, start provider gate | Both transports pass; reference adaptation recorded |
| M1 — independent domains | Models/topics, sensors, local controller/light, local tests; same code on A/B | Config schema and policy validation, Crossbar smoke, registry schema | E1 passes with Ubuntu disconnected |
| M2 — direct data spike | Temporary manually authorized B→A assignment with source/destination mapper | Define mock assignment/ACK fixtures; test policy and SQLite transactions | One observation follows actual peer route; forbidden stable-input write fails |
| M3 — federation control | Agent WAMP register/poll/ack, local snapshot requester, install/remove routes | Register/discover/snapshot RPCs, assignment state machine, health/revision | E2 passes; authorized API-driven route works; no hardcoded peer in controller |
| M4 — declarative flow | Dynamic updates and expiry/reconnect tests | IOFlow CRD/RBAC, reconciler sync/status/finalizer | E3 works by `kubectl`; no process restart |
| M5 — resilience | Sensor B stop/restart, control-outage tests | Fault status, recovery, bounded cleanup, logs | E4 passes; no duplicate effective routes |
| M6 — integrated evaluation | Retain A and B receipts and failure logs | Correlate board identity, policy, route and ACK evidence | R01–R10 passed or unresolved tests listed as incomplete |

Suggested schedule: week 1 M0–M2 and external provider investigation; week 2 M3; week 3 M4–M5; week 4 M6, repeat tests and write report. Adjust to exam date and actual gate results. Neither Windows PC needs an independent implementation or a separate developer. Do not wait until week 4 to find out whether Crossplane provider development is required. If a custom provider is mandatory, reduce optional work immediately.

### First code commit: smallest runnable slice

Create `common/models.py`, `common/topics.py`, `domain/sensor.py` and `tests/unit/test_models.py`, `test_topics.py`, `test_sensor.py`. No WAMP, registry, CRD or Crossplane code in this first slice. Start with a pure function yielding a deterministic observation and a strict schema. Add MQTT publishing and run it independently on both Windows PCs. Next implement local controller and light, then the manual route M2. Avoid coupling simulator code to the future coordinator API.

Commit/checkpoint suggestions: `chore/bootstrap`, `feat/shared-contracts`, `feat/local-traffic`, `feat/direct-mqtt-route`, `feat/wamp-registry`, `feat/flow-leases`, `feat/ioflow-reconciler`, `test/fault-recovery`, `docs/evaluation`. Do not merge a contract-breaking change without updating tests and this document.

### Intended process startup order (once corresponding milestones are implemented)

1. Start Mosquitto on each Windows PC, then `domain.light`, `domain.traffic_controller`, and `domain.sensor` in separate terminals. Verify each local loop first.
2. Start the Ubuntu Crossbar router, then `federation.coordinator`, then `domain.agent` on both PCs. Confirm both registrations and current sensor health. Run `domain.request` to verify E2.
3. Start `sdio.controller` on Ubuntu after creating the namespace and CRD. Apply the example IOFlow. Inspect status and local application logs; no Windows application restart is needed.

For all Python processes use the module CLI convention in §5 and the corresponding machine-specific config. For example, on PC1 after installing the project's package in the venv:

```powershell
.\.venv\Scripts\python.exe -m sdio_federated_iot.domain.sensor --config configs/domain-a.yaml
```

Use a separate terminal per process in development so a component can be stopped independently for fault tests. These entry points must be written first; they are not commands that run against the current empty repository.

### Final deployment after host tests

Deploy project Crossbar, coordinator and reconciler on single-node K3s. Use one replica for each; coordinator gets a PVC for SQLite, `Recreate` strategy; controller uses the service account in §10. Use ConfigMaps for nonsecret config and Secrets for TLS/credentials. Expose only the project WSS endpoint to the two Windows machines (NodePort 30443 proposed); internal WAMP clients use a suitable service address with matching TLS identity. Configure readiness checks against actual functionality (router listening and coordinator RPC availability), not just process existence. Host-mode development ports may differ from deployed endpoint; update domain config only, not application code. Record image versions/digests and resources. No central data relay pod. S4T deployment separately follows its verified service requirements; resource limits depend on measured capacity, especially if Ubuntu shares a 16 GB host with Windows.

## 14. Tests, observability and evaluation

### 14.1 Unit and integration checklist

| Test | Expected outcome |
|---|---|
| Schema rejects negative counts, wrong types, malformed IDs | No invalid message passed downstream |
| Policy default deny and local export revoked | Discovery excludes source; snapshot/stream denied |
| Topic builder cannot accept wildcards in IDs | No wildcard injection into route |
| Agent sees stale session/revision ACK | Coordinator does not mark configured |
| Same-generation rebind after sensor restart | New revision; old messages rejected |
| Same healthy manifest applied repeatedly | No additional route or revision |
| Destination-before-source ordering | No source grant before valid destination ACK |
| Destination lease expiry | No remote acceptance even if B still publishes |
| QoS 1 duplicate and source boot restart | Duplicate suppressed; legitimate new boot accepted |
| Sensor silence, agent still polling | Resource unhealthy despite domain liveness |
| Intent sync absent but coordinator available | No renewal past intent deadline |
| Invalid WAMP role / peer MQTT topic | Broker/router deny; no input delivery |
| Unassigned peer ingress within allowed prefix | Destination drops; controller sees nothing |
| Two flows target same slot | One binding; other denied with explicit reason |
| Disable/delete while agent offline | No false ACK; cleanup after proven expiry |
| Coordinator restart / SQLite restored | No old grants reused; fresh sync/registration/revision |
| Illegal local phase transition | Light simulator refuses immediate unsafe change |

Use injected clocks for expiry unit tests. Integration tests should run an isolated local broker/router first; repeat essential cross-domain tests on all three machines. Record whether tests are unit, same-host integration or actual multi-host. Mock tests do not establish network behavior.

### 14.2 Exam scenarios

| Experiment | Procedure | Pass criteria |
|---|---|---|
| E1 Local independence | Disconnect Ubuntu control; start local broker, sensor, controller, light on both PCs | 10 minutes of local operation; no invalid phase transitions; local-only mode |
| E2 Discover/snapshot | Register both agents; request one authorized sample from A, repeat with denied policy | Correct B sample and request ID; no continuous input; denied request leaks no resource metadata |
| E3 Dynamic route | Apply flow, inspect bound source/ACKs/status, observe B data and controller mode; disable, re-enable, delete | Normal activation target ≤10 s; direct path proven; A controller PID/config hash unchanged; removal effective |
| E4a Sensor silence | Stop only Sensor B, keep Agent B and brokers running; restart sensor | A local-only within 5 s of last accepted sample + tolerance; B sensor marked stale; recovery with fresh sample/new revision if route revoked |
| E4b Management outage | Stop project Crossbar or coordinator/isolated Ubuntu management connectivity, leaving peer LAN up; restore | Direct stream may initially continue, then leases expire; no further acceptance past lease; local control persists; fresh sync and recovery after restoration |

R10d includes a separate WSL2 outage. Optional additional tests include peer LAN loss (PC2→PC1), coordinator crash/restart, policy changes during a live stream. Stopping WSL2 on A must leave both native Windows loops running. Powering off PC A also loses the destination. Avoid disabling the whole network adapter when the intended test is management-only outage. Since E4b has no control plane during the fault, record endpoint logs rather than inventing central status. If Crossbar alone is stopped, coordinator may still run; record exact fault and timestamps.

For direct-path evidence capture only lab traffic metadata on B's or A's interface (e.g. peer IP/port and connection direction, with permission), correlate packet times with route logs; TLS hides payload and that is expected. Confirm no corresponding steady sensor payload over WAMP; one-shot snapshot is an explicit exception. Capture process IDs and hashes of traffic application/config before and after the IOFlow changes. A stable preconfigured local input slot is allowed; a hardcoded Sensor B endpoint in Controller A is not.

### 14.3 Log schema

Every service emits JSON lines with `ts_utc`, `monotonic_ms` (host-local), `host`, `component`, `domain`, `event`, `level`, `run_id`; add `flow_uid`, `generation`, `revision`, `request_id`, `resource_id`, `boot_id`, `sequence`, `reason`, `duration_ms` when applicable. Never log passwords, tokens or private keys. Recommended events:

```text
sensor_sample / local_input / light_transition / controller_mode
register_ok / poll_failed / resource_stale / discovery_allowed / discovery_denied
flow_requested / binding_resolved / destination_installed / source_installed
peer_publish / peer_received / input_accepted / input_rejected
lease_expired / route_removed / fallback / recovery / cleanup_complete
```

Example `input_accepted` log (illustrative, not measured):

```json
{"ts_utc":"2026-12-15T15:00:00.150Z","monotonic_ms":182000,"host":"pc1","component":"input_mapper","domain":"intersection-a","event":"input_accepted","level":"INFO","run_id":"e3-001","flow_uid":"a3c95c21-6ea4-4fa2-b38c-142b78132968","revision":1,"resource_id":"sensor-b","sequence":1042}
```

### 14.4 Metrics and reporting

| Metric | Measurement definition |
|---|---|
| Discovery latency | Requester monotonic request start → authorized response |
| Configuration convergence | Desired state accepted → both current revision install ACKs |
| Flow establishment | K8s apply acceptance → first accepted target sample |
| Observation delivery latency | Source observation UTC → target receive UTC only with quantified clock skew |
| Fallback time | Last accepted remote input → controller local-only event (same host monotonic clock) |
| Revocation acceptance cutoff | Coordinator observes revoke → last target accepted sample; note sync delay separately |
| Recovery time | Fault restored → first accepted fresh sample on recovered flow |
| Cleanup time | Disable/delete accepted → confirmed cleanup/expiry |
| Success rate | Valid completed trials divided by attempted trials; categorize failures |

Use synchronized clocks for cross-host intervals; record skew or use same-host/RPC round trip for measurements that cannot be synchronized. Record lab topology, WSL2 resources, versions, transport/security config, sample rate, and scenario/fault. Suggested CSV fields: `run_id,experiment,trial,flow_uid,revision,start_utc,end_utc,metric,value_ms,outcome,reason,clock_skew_ms`. Run 5 initial debug trials, then aim for 30 repeated trials per timed transition where feasible; report actual count, median, p95 and failures. Normal healthy LAN targets: flow activation ≤10 s, recovery ≤15 s, fallback ≤5 s after last valid input, cleanup consistent with §9.4. Do not silently drop failed runs or present targets as results. The main scientific/engineering claim is successful dynamic flow configuration and bounded behavior under faults, not congestion improvement.

## 15. Definition of done and open decisions

Core project is complete only if the two real Windows machines operate independently, an authorized Kubernetes IOFlow creates a direct B→A sensor route, Controller A consumes it without code changes or restart, revoke removes it, and failures produce documented local fallback and recovery. Static bridges, hardcoded peer source in the application, and manually editing route code are not sufficient. Full integration requires R09 and R10 against the same board and source. Report partial demonstrations explicitly. An offline dashboard run cannot satisfy these tests.

Before treating this version as final, confirm with the professor:

1. Hybrid local MQTT / central WAMP is acceptable, despite the original Crossbar-based domains.
2. Direct peer forwarding and fixed LAN mapping satisfy the intended SDI/O controller/I/O-router/network-topology requirements (or identify required additional behavior).
3. Confirm virtual board placement and whether an observe-only milestone is accepted separately from full provisioning.
4. Whether one-shot snapshot via central WAMP is acceptable as a separate exception to the direct streaming path.

Technical blockers: peer TCP reachability and WSL2 networking not yet demonstrated; Windows Mosquitto and Ubuntu Crossbar compatibility not tested on actual hosts; full S4T service resource requirements and provider operation unverified; proposed schema/RBAC and lease implementation not executed. Decisions made for this spec: one direction, one remote slot, one CRD, periodic reconciliation/polling, static topic-prefix ACL plus trusted mapper, no FastAPI, no third MQTT broker, central RPC snapshot, sample timing/traffic rules. These are engineering choices, not professor requirements or measured results. Record any approved changes in an ADR before implementing dependent features.

## Appendix A — source and documentation register

Project basis: supplied reference diagrams (page 32 request/data sequence and next detailed forwarding diagram) and the earlier implementation specification (`Pasted text(2).txt`), especially its separation of planes, authorization, flow lifecycle, evaluation and integration gates. This revision changes the older central MQTT relay, four initial CRDs, FastAPI transport and no-peer-connectivity assumption to the proposed hybrid direct design. The supplied text file still contains the older baseline; it is not evidence that the revised repo file was already changed. No repository write has been performed by this document creation.

Official implementation references reviewed 15 December 2026:

- [S1] [MDSLab provider-s4t README](https://raw.githubusercontent.com/MDSLab/S4T_auto_deploy_4Kubernetes/main/crossplane-provider/README.md) — template documentation. Compare the pinned controller and actual deployed CRDs in §12.
- [S2] [MDSLab Stack4Things IoTronic Compose deployment](https://github.com/MDSLab/Stack4Things_DockerCompose_deployment) — virtual Lightning-Rod board, Crossbar and deployment dependencies.
- [S3] [Crossplane import existing resources](https://docs.crossplane.io/v2.5/guides/import-existing-resources/) — observe-only workflow when supported by the actual provider.
- [S4] [Crossbar router configuration](https://crossbario.readthedocs.io/en/stable/Router-Configuration.html) and [authentication](https://crossbario.readthedocs.io/en/stable/Authentication.html) — WAMP routing, realm and role authorization.
- [S5] [Autobahn Python getting started](https://autobahn.readthedocs.io/en/v26.10.1/getting-started.html) — asyncio components and routed calls/registrations.
- [S6] [Eclipse Paho MQTT Python](https://eclipse.dev/paho/clients/python/docs/) — MQTT protocol selection, callback API, network loop and publish/subscribe.
- [S7] [Mosquitto download](https://mosquitto.org/download/), [configuration manual](https://mosquitto.org/man/mosquitto-conf-5.html), [ACL plugin](https://mosquitto.org/documentation/plugins/acl-file/) and [listener settings migration](https://mosquitto.org/documentation/listeners/per-listener-settings/) — installation and access control; use release-specific syntax.
- [S8] [Kubernetes CRDs](https://kubernetes.io/docs/tasks/extend-kubernetes/custom-resources/custom-resource-definitions/), [API concepts](https://kubernetes.io/docs/reference/using-api/api-concepts/) and [finalizers](https://kubernetes.io/docs/concepts/overview/working-with-objects/finalizers/) — custom APIs, watch/list and cleanup lifecycle.

These sources support the underlying software capabilities, not the custom endpoints, timing guarantees or verified deployment of this prototype. Freeze exact versions and replace example configuration with tested artifacts during M0–M6.


## Appendix B — Python type mapping

### Reading the typed diagrams

A field such as `vehicleCount: int` holds a whole number. In `onLocal(obs: Observation): None`, the argument is a complete observation and the method returns no value. In `decide(now: float): Decision`, the result is a record. A trailing `?` permits absence, so `Observation?` means `Observation | None` in Python. A missing reading differs from a measured count of zero.

**Scope.** The protocol examples, CRD and SQL definitions govern serialized data. The class diagrams propose internal Python types and method boundaries wherever the specification is silent. Names use UML camelCase. Keep the specified wire keys and Python snake_case. Async signatures show the result after awaiting. An adapter inherits the operations of the port it implements. The Stack4Things port requires verified API methods for integrated runs.

**Worked example.** Sensor B produces a count of 25 (HIGH). A valid RouteEnvelope carries that Observation to A. With a local count of 10 the next green target is 10 + 2 + 5 = 17 seconds. After remote expiry it becomes 10 + 2 = 12 seconds. Missing local data selects fixed timing. The light applies changes at a legal phase boundary.

### Type dictionary and implementation notes

| Type | Meaning and representation |
|---|---|
| str, int, float, bool, bytes, None | Text, whole number, floating-point value, Boolean, binary payload and no result. Monotonic time is a local float in seconds. |
| UUID, datetime | Validated UUID and timezone-aware UTC time. Encode as strings at JSON boundaries. Keep the Kubernetes UID as opaque text. |
| List[T], Set[T], Map[K, V], Queue[T] | Ordered collection, unique collection, key-to-value mapping and bounded message queue. |
| ResourceKey, TargetRef, Endpoint | Pairs of domain and resource IDs, domain and input slot, or host and integer port, respectively. |
| Selector, Inventory, ResourceKind | Selector carries domain, capability, schema and optional pinned resource. Inventory is a list of ResourceDescriptor records. Kind follows the registration contract. |
| Density, Phase, FailurePolicy | LOW (0–9), MEDIUM (10–19), HIGH (20–100). Light phases are GREEN, YELLOW and RED. The supported failure policy is LocalOnly. |
| Role, Operation, AckResult | Source or destination role, install or remove operation and validated result code. Preserve lowercase wire values such as source, install and ok. |
| FlowPhase | Pending, Installing, Ready, Degraded, Denied, Invalid or Disabled. Internal cleanup does not add a CRD phase. |
| SensorProfile, TimingLimits, Decision | Simulation script, integer timing bounds and proposed decision record with nextGreenSeconds (int) and mode (LOCAL_ONLY or LOCAL_PLUS_REMOTE). |
| GrantMap, DedupWindow | Map route identity and role to ActiveAssignment. Within each revision keep a bounded map from resource ID and boot UUID to the highest accepted integer sequence. |
| Registration, Session, HealthReport | Registration associates inventory with a session. Session tracks authenticated identity and session UUID. HealthReport groups sensor and route health, with ages in milliseconds. |
| PollResponse, SnapshotReply | PollResponse contains sessionId (UUID) and assignments (List[Assignment]). SnapshotReply contains requestId (UUID) and observation (Observation). RPC adapters supply session context. |
| Flow, FlowSnapshot, StoredFlow | Kubernetes object with metadata, spec and optional status. A sync snapshot includes controller and request UUIDs and the flow list. StoredFlow follows the flows table. |
| FlowState, FlowEvent, FlowAction | Internal state including cleanup progress, input event and next reconciliation action. Keep these separate from the public phase. |
| Permission, LeaseBounds | Allowlist entry and configured minimum and maximum grant duration in seconds. |
| Json, Message, Handler, RpcHandler | JSON-compatible value, MQTT topic and payload pair, message callback and RPC callback. |
| PahoClient, WampSession, Connection, Transaction, Node | Library client, WAMP session, SQLite connection, transaction scope and external node metadata for integrated runs. |

**Boolean conventions proposed for implementation.** accept returns true for an accepted observation. compareStatus returns true when a patch is needed. checkSlotConflict returns true for a conflict. An RPC failure raises an error. Never treat a failed poll as an empty assignment list.

### Boundary checks

| Boundary | Verify |
|---|---|
| MQTT observation | Map vehicle_count to vehicleCount and traffic_density to trafficDensity. Reject booleans, fractions and out-of-range counts. Check density against the count. |
| Route envelope | Preserve the nested observation and verify flow_uid, assignment_revision, target_domain and target_slot before delivery. |
| WAMP grant | Reconstruct the grouped RouteBinding from the flat assignment fields. Compute a new monotonic deadline locally from lease_seconds. |
| Kubernetes | Map maxAgeSeconds to max_age_seconds in the assignment. Keep generation and assignmentRevision independent. Ready does not imply fresh data. |
| SQLite | Retain TEXT and INTEGER affinity from the DDL. Validate decoded JSON before use. Runtime grants expire locally and must be re-established after restart. |

See the [typed class reference](detailed-software-design.md#typed-design-reference) for all proposed signatures.
