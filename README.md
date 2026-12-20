# SDI/O Federated IoT Prototype

Prototype for authorized, declarative SDI/O resource federation across autonomous
smart-traffic domains. Traffic and simulated intersections are the demonstration
workload; this is not a traffic-optimization or road-safety system.

## Topology

Three logical environments run on two physical Windows PCs, joined by an external
phone hotspot or router:

- **Windows A / `intersection-a`**: native Mosquitto A, local simulated edge application,
  destination input mapping, shared contracts and simulation.
- **Windows B / `intersection-b`**: native Mosquitto B, local simulated edge application,
  shared agent and transport adapters, source forwarding.
- **Ubuntu management / `sdio-mgmt`**: WSL2 on Windows A; Crossbar/WAMP, coordinator,
  SQLite, K3s reconciler and verified Stack4Things/Crossplane integration.

Continuous observations take the direct path Sensor B -> Broker B -> Agent B ->
Broker A -> Agent A -> stable local input -> Controller A. Ubuntu coordinates over
WAMP; only an authorized one-shot snapshot may carry an observation through Ubuntu.
See [`AGENTS.md`](AGENTS.md) and `docs/` for the governing design.

## Current implementation status

This repository is under incremental implementation. Windows A **Milestone 1**
foundation and **Milestone 2** destination authorization boundary currently provide:

- strict Pydantic wire contracts for `Observation`, `RouteEnvelope`, flat
  `Assignment`, `Ack`, and `Endpoint` in `common/models.py`;
- canonical MQTT topic builders with identifier and wildcard-injection checks in
  `common/topics.py`;
- UTC and injectable monotonic clocks in `common/clock.py`;
- validated domain YAML loading in `common/config.py`; credential references are
  names only and are never resolved or logged by this layer;
- a deterministic simulated sensor in `domain/sensor.py`;
- a legal `GREEN -> YELLOW -> RED -> GREEN` phase machine in `domain/light.py`;
- local/remote controller timing policy, monotonic reception timeout and matching
  revocation handling in `domain/traffic_controller.py`;
- `DestinationMapper` in `domain/input_mapper.py`: synchronous, lock-serialized
  destination authorization with session-bound grants, poll-start monotonic lease
  deadlines, strict payload/envelope validation, source freshness checks, bounded
  per-boot sequence deduplication, retirement of revoked/expired revisions, and
  inactive status publication. Accepted raw envelope bytes are published unchanged
  to the stable local input topic with QoS 1 and retain disabled;
- shared positive JSON contract fixtures in `tests/fixtures/contracts/`.

The mapper accepts an injected `Clock` and narrow `DestinationPublisher` port; it
has no MQTT/WAMP SDK dependency. Unit tests cover authorization, lease/renewal,
session transitions, deduplication, validation and serialization. The separate
`tests/integration/test_in_memory_pipeline.py` suite is an **in-memory** mapper to
`TrafficController` pipeline using a fake clock and local fake delivery link; it is
not MQTT, WAMP, LAN, broker, multi-host, or acceptance evidence.

Not yet implemented or verified: MQTT/WAMP transport adapters, `DomainAgent`,
source forwarding, snapshot requester, coordinator, SQLite persistence, Kubernetes
reconciler, Crossplane/Stack4Things provider integration, Windows B deployment, or
any live LAN/multi-host test. Unit and in-memory tests in this repository are not
acceptance evidence for R01-R10.

### Open contract questions for cross-owner review

- Destination session lifecycle: the isolated mapper profile auto-binds the first
  authenticated `session_id`; a new session is announced with `begin_session`, which
  makes an active grant dormant and publishes `SessionChanged`. Same-revision
  reinstall under the new session retains deduplication until the old deadline.
  Confirm this against the `DomainAgent` reconnect flow.
- `controller.fixed_green_seconds` is an optional field used when local sensor input
  is missing. If omitted it defaults to `base_green_seconds` (10 seconds in the example).
- The wire key `schema` is represented internally as `schema_` to avoid shadowing
  Pydantic's deprecated `schema` attribute.
- Confirm the narrow `DestinationPublisher.publish(topic, payload, *, qos, retain)`
  contract and status-topic readiness behavior against the B/Ubuntu adapters.

## Windows A local setup

The specification targets Python 3.12. `pyproject.toml` requires Python 3.12 or
newer; record the actual interpreter and resolved dependency versions when testing.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

The example configuration is `configs/domain-a.example.yaml`. It contains
credential environment-reference names only; never commit real credentials,
private keys, kubeconfigs, or raw secret-bearing logs.
