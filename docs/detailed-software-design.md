# SDI/O federation and infrastructure management · detailed design
## SDI/O-based federated IoT infrastructure for smart traffic

**Version 1.0 · companion to SDS v0.3 and implementation specification v1.0**  
**Status:** proposed design for implementation and review, not an implemented or validated system.  
**Deployment:** Windows A and B on two physical PCs. Ubuntu WSL2 runs on A. The native A broker stays outside WSL2.

### 1. Purpose and design baseline

This addendum converts the SDS into object, data and software-pattern designs without providing application source code. It retains two local MQTT brokers, Crossbar/WAMP for centralized control, direct B-to-A MQTT data delivery, and the Kubernetes `IOFlow` custom resource. The Super Broker comprises the reused Crossbar router and our Python coordinator; it is not a custom messaging engine. The integrated demonstration binds a verified provider-managed board to the source used by the IOFlow. No continuously forwarded observation is routed through Ubuntu.

#### 1.1 What the project must prove

Can one authorized Kubernetes request configure and retire a cross-domain input linked to a verified Stack4Things board while both applications retain local control? Use smart traffic as a visible test. Evaluate management effort, delivery and recovery. No traffic optimization or research novelty is assumed.

| Prior work or baseline | Decision | Evidence for this extension |
|---|---|---|
| [2025 Kubernetes and Stack4Things study](https://unifind.unime.it/resource/item/459585) | Reuse the provider approach. Check installed versions against the actual source | Matched Kubernetes and IoTronic identifiers, restart and cleanup |
| Supplied Super Broker sequence | Keep central authorization and direct domain delivery. Crossbar routes WAMP RPCs, the coordinator decides grants | Destination ACK precedes source ACK. Trace B → A without a central MQTT relay |
| Earlier domain Crossbar and web/database prototypes | Adapt domain messaging to Mosquitto MQTT/TLS for scoped local topics. Use a single SQLite writer instead of adding Flask, Express or MariaDB services | Record topic isolation, failure behaviour and the limits of one replica |
| Network topology controller | Use configured endpoints on a private LAN | Record reachability. No programmable network control claim |
| Existing IoTronic interface | Evaluate inventory and lifecycle screens first | Add only missing mapping, eligibility, revision and expiry views |
| Project extension | Join a verified infrastructure identity to SDI/O eligibility | Remove only the association while B stays online. Observe cutoff and recovery |

#### 1.2 Who owns each decision

The operator selects a board for a resource. Crossplane reconciles the board with IoTronic. Lightning-Rod provides device-side connectivity. The coordinator verifies the external association and authorizes routes. The Kubernetes controller owns IOFlow status and finalizers. A and B enforce monotonic deadlines locally. See [the full integration contract](implementation-specification.md#12-stack4things-and-crossplane-integration-gate).

Example: B reports 25 vehicles and A counts 10. A requests 17 seconds for its next green while the remote reading is fresh. Once expired, A requests 12 seconds. The current light phase continues. The diagnostic question is whether changing the infrastructure association causes the correct timing fallback while the sensor keeps publishing.

#### 1.3 Interface boundaries

The separate Flow Lab prototype is an offline teaching tool. Its synthetic clock and simplified lease cannot prove distributed behaviour. A future operator view should show requested versus observed state, evidence age, both ACKs, last accepted sample age and a human-readable fallback reason. Keep raw traffic at the edges. Allow read-only viewing by default. Require scoped authorization and audit for changes to IOFlow. Fault controls belong only in disposable tests. Do not retain or replay offline commands on a live deployment.


**Design decision:** use a lightweight ports-and-adapters architecture with object-oriented components where state has a lifetime, functional core logic where behavior can be calculated from input, and procedural orchestration at entry points. Use an asynchronous event-driven runtime for messaging and a declarative reconciliation loop for configuration. This is a hybrid of complementary approaches, not a requirement to use a single programming paradigm everywhere. Avoid a framework or design pattern unless it solves a real problem in this project.

### 2. Architectural layers and boundaries

| Layer | Responsibility | Location |
|---|---|---|
| Domain model | Observation, resource descriptor, flow intent, route binding, lease, ACK, phase and timing rules | Shared package |
| Edge application | Local sensor/light/controller loops; domain agent; source forwarder and destination mapper | Both Windows PCs; same code, distinct configuration |
| Control application | Federation registry, authorization, effective route coordination, lifecycle and reconciliation | Ubuntu |
| Ports | Small contracts for MQTT, WAMP, storage, clocks, Kubernetes, external resource lookups | Shared or owning package |
| Adapters | Paho, Autobahn, SQLite, Kubernetes client, verified S4T API | Appropriate processes |
| Infrastructure | Mosquitto A/B, Crossbar, K3s, persistent storage, TLS, verified Crossplane provider for integrated runs | Three machines |

Dependencies point toward business/application logic and its interfaces. The composition root (the process entry point) constructs concrete adapters and injects them. The domain model never imports broker SDKs, database connections or Kubernetes clients. Edge applications never open Ubuntu's database. The reconciler never queries SQLite directly; it uses the coordinator's WAMP contract. Separate process boundaries do not imply a new microservice for each class.

### 3. UML class design

The class model is split into three views of one design so it remains readable. Green headers denote behavior-bearing components, blue shared records, amber interface/strategy contracts, and purple infrastructure adapters. Solid arrows denote directed use/association; dashed arrows denote dependency, hollow-triangle dashed arrows realization, filled diamonds composition. This is a UML-style design, not generated documentation of existing Python classes. Attribute and operation names are illustrative UML labels; preserve the implementation specification's Python snake_case names when coding. `+` denotes public operations/data; `-` denotes internally owned state. Shared value types are immutable after validation.

#### Reading the typed diagrams

A field such as `vehicleCount: int` holds a whole number. In `onLocal(obs: Observation): None`, the argument is a complete observation and the method returns no value. In `decide(now: float): Decision`, the result is a record. A trailing `?` permits absence, so `Observation?` means `Observation | None` in Python. A missing reading differs from a measured count of zero.

**Scope.** The protocol examples, CRD and SQL definitions govern serialized data. The class diagrams propose internal Python types and method boundaries wherever the specification is silent. Names use UML camelCase. Keep the specified wire keys and Python snake_case. Async signatures show the result after awaiting. An adapter inherits the operations of the port it implements. The Stack4Things port requires verified API methods for integrated runs.

**Worked example.** Sensor B produces a count of 25 (HIGH). A valid RouteEnvelope carries that Observation to A. With a local count of 10 the next green target is 10 + 2 + 5 = 17 seconds. After remote expiry it becomes 10 + 2 = 12 seconds. Missing local data selects fixed timing. The light applies changes at a legal phase boundary.

#### 3.1 Shared domain classes

![Shared domain class diagram](01-shared-domain-model.svg)

| Class / record | Design responsibility and invariants |
|---|---|
| DomainIdentity | Canonical domain and broker identity. Domain identity comes from authenticated control context, never an arbitrary message field. |
| ResourceDescriptor | Unique `(domain_id, resource_id)`; validated kind, capability, schema and topic/slot. Export permission alone is insufficient to grant access. |
| IOFlowSpec | Desired source selector, target slot and constraints from Kubernetes; key is UID rather than name. Generation is the Kubernetes desired-state version. |
| RouteBinding | Resolved concrete route; durable assignment revision independent of generation. Changing effective route requires a new revision. |
| Assignment | Immutable per-role grant for one route revision; conveys duration, not a foreign monotonic timestamp. |
| ActiveAssignment | Runtime deadline and session; same-revision renewal changes the local deadline, not subscription identity. Never persist a monotonic deadline for reuse after restart. |
| Observation | Sensor identity, boot UUID, increasing sequence, UTC source timestamp, vehicle count and derived density. Validate at trust boundaries. |
| RouteEnvelope | Observation plus target/flow/revision routing metadata. Preserve the original observation. |
| Ack | Exact UID, revision, role, session and operation; retry safely. Stale ACK cannot make a current route ready. |
| FlowStatus | Observed generation, effective revision, configuration readiness, data freshness and cleanup status. These are separate facts. |

Use Pydantic for validated transport records as planned; frozen dataclasses or equivalent immutable records are suitable for purely internal values. Do not duplicate every record into two representations unless the boundary demands it. Enumerations for resource kind, phase, role, operation and flow status prevent accidental magic-string variation. No generic `BaseEntity` hierarchy is needed.

#### 3.2 Windows edge classes

![Edge UML class diagram](02-edge-class-diagram.svg)

| Class | Module in existing implementation contract | State and responsibility |
|---|---|---|
| SensorSimulator | `domain/sensor.py` | Owns profile, sensor boot identity and sequence. Generates one observation per tick; profile evaluation can be a pure function. |
| TrafficController | `domain/traffic_controller.py` | Owns local and accepted remote input cache, receives revocation and timeout, selects bounded future phase duration. Does not connect directly to a remote broker. |
| LightStateMachine | `domain/light.py` | Sole owner of simulated phase transitions and minimum durations; local command received through the process's MQTT shell. No external traffic-light control. |
| TimingPolicy | `domain/traffic_controller.py` | Small strategy or pure callable using local observation and optional fresh remote input. Can swap scripted policy in a test. |
| DomainAgent | `domain/agent.py` | Registers inventory, owns control session, handles authoritative polls, applies/removes assignments, produces ACKs and health reports, handles snapshots. |
| SourceForwarder | `domain/forwarder.py` | Subscribes to approved local observations, holds source grants and scoped peer MQTT clients, forwards only on active routes. |
| DestinationMapper | `domain/input_mapper.py` | Owns destination grants, validates exact ingress/identity/revision/freshness, deduplicates, publishes stable input/status. |
| MessagingPort / PahoMqttClient | `domain/mqtt_client.py` | Narrow publish/subscribe adapter; encapsulates network callbacks, bounded queues and connection acknowledgments. One instance per relevant local/peer connection. |
| FederationPort / AutobahnWampClient | `domain/wamp_client.py` | Authenticated registration, polling, ACK, discovery and snapshot calls. Registers source read procedure for the local agent. |
| Clock | `common/clock.py` | UTC for observation timestamps; monotonic for elapsed time; fake clock for deterministic tests. |

DomainAgent composes optional source and destination roles rather than using `AgentA` and `AgentB` subclasses. Both PCs run the same classes; config enables roles. Agent B can cache its own sensor for an authorized snapshot without activating a stream. The separate `domain/request.py` CLI is a procedural requester that sends a correlated local MQTT query and receives a reply; it need not be a persistent class.

**Local loop:** Sensor publishes to Mosquitto, controller consumes local input and optionally mapped remote input, controller publishes a local phase-duration request, light machine applies it at legal phase boundaries. The light machine owns phase timing even if a controller requests a change. A live remote input may influence timing but cannot bypass allowed transitions. This is a simulation, not road-safe control software.

#### 3.3 Ubuntu control classes

![Management UML class diagram](03-management-class-diagram.svg)

| Class | Module | Responsibility |
|---|---|---|
| KubernetesController | `sdio/controller.py` | Reads desired IOFlows, persists cleanup finalizer before offering routes, sends fresh complete snapshots and patches only observed status for current UID/generation. |
| FlowReconciler | `sdio/reconcile.py` | Converts objects to intent, compares observed state and decides whether cleanup allows finalizer removal. Does not install forwarding itself. |
| KubernetesPort / KubernetesClient | `sdio/controller.py` (extract adapter if needed) | Wrap list/get and status/finalizer operations. A failed list is not an empty desired set. |
| CoordinatorPort / WampCoordinatorClient | `sdio/controller.py` or shared transport wrapper | Authenticated `sdio.controller.sync` RPC to coordinator; no direct access to database. |
| FederationCoordinator | `federation/coordinator.py` | Registers RPC handlers, maps authenticated domain/session, delegates operations; handles bounded snapshot RPC without granting a stream. |
| ResourceRegistry | `federation/registry.py` | Inventory, approved resources, health and liveness. A live agent is not proof of a live sensor. |
| PolicyEvaluator | `federation/policies.py` | Default-deny decisions for snapshot and continuous read; checks local export and administrator allowlist. |
| AssignmentManager | `federation/assignments.py` | Single logical owner of route revisions, destination-before-source installation, leases, ACK validation, effective state and cleanup. |
| BindingResolver | `sdio/bindings.py` (shared pure module used by coordinator, or move to `federation/bindings.py`) | Deterministic source selection, schema and slot compatibility; retain healthy existing binding; prevent competing writers to same slot. |
| FlowLifecycle | `federation/assignments.py` | Pure transition/next-action logic; keep separate from RPCs and SQL. May be functions instead of a class. |
| CoordinatorStore / SQLiteStore | `federation/store.py` | Repository interface and SQLite implementation; transaction for revision allocation and ACK changes. |
| ExternalResourcePort / Stack4ThingsAdapter | `integrations/stack4things/adapter.py` | Read board identity and status through verified APIs for admission and renewal. No per-message external lookup. |

**Ownership clarification:** the Kubernetes-side reconciler translates and syncs desired intent; the coordinator is the sole authority allocating effective routes and revisions. Put the binding resolver in a pure shared module (or under federation) so there are not two competing implementations. The names above are design-level refinements of the existing module contract, not a requirement for a new file per class. Crossplane is an external controller with its own API and managed types, not a superclass of the SDI/O controller.

### 4. Database and information design

#### 4.1 Physical SQLite ER diagram — baseline

![Physical SQLite ER diagram](04-database-er.svg)

This view follows the four-table schema in implementation specification §9.1. PK = primary key; FK = enforced foreign key once SQLite foreign keys are enabled. Solid crow-foot links represent declared foreign keys (one parent to zero or many children). Dashed links are logical references only; do not assume SQLite validates JSON references or acknowledgment domain identity under the baseline schema.

| Table | Key | Purpose |
|---|---|---|
| `domains` | `domain_id` | Latest registration/session and observed inventory summary, last seen UTC for diagnostics. |
| `resources` | `(domain_id, resource_id)` | Observed resource metadata and health. Domain foreign key is declared. |
| `flows` | `uid` | Durable desired-state mirror, last resolved binding, current revision, phase, tombstone/cleanup state. |
| `acknowledgments` | `(flow_uid, revision, domain_id, operation)` | Latest result for each operation on a revision and domain. Flow FK is declared. Session must be validated by coordinator. |

In integrated runs store the admitted tuple (providerScope, managedUid, externalBoardId) inside the existing coordinator-owned flows.binding_json. Read missing identity as unverified. Keep operator mapping separate from resources.metadata_json. No extra SQL table or agent-controlled verification bit is required. Revalidate live evidence after restart.

A flow can be unbound; `binding_json` is nullable. A resource can be referenced by multiple flows, but each target slot has at most one effective route. Acknowledgments from older revisions may be retained for audit but cannot count toward current readiness. This schema is adequate for the one-way B-to-A MVP; it is not a complete normalized history of every route version.

#### 4.2 Logical ER diagram — information across stores

![Logical information ER diagram](05-logical-er.svg)

This is not a second SQL schema. It separates data that exists conceptually from where it is actually stored. `FederationPolicy` comes from administrator configuration; `IOFlow` desired state is Kubernetes-owned; `RouteBinding` is represented by the persisted current flow row and binding JSON; `ActiveGrant` is ephemeral memory, not a database lease table. Observations are ephemeral messages on Windows, not a central telemetry table. The project's IOFlow is not a Crossplane managed resource.

| Source of truth | Owner | Persistence |
|---|---|---|
| Desired continuous IOFlow | Kubernetes | K3s state store |
| Approved allowlists and local export permissions | Operator and edge domain | Validated config; no central override of local denial |
| Effective route and revision / ACK results | Coordinator | SQLite persistent volume |
| Runtime lease and live session validation | Coordinator and each endpoint | Memory; fail closed after restart |
| Last observations and deduplication | Sensor/forwarder/mapper/controller | Bounded local memory; no replay of stale samples |
| External node attributes | Verified Stack4Things service/provider | External service; operator mapping and coordinator verification cache |
| Experiment history | Test runner/structured logs | Sanitized local logs and CSV, not live routing state |

#### 4.3 Integrity and database transactions

Use one SQLite database on Ubuntu, one logical coordinator writer, short parameterized transactions, FK checks on every connection and a schema version. Persist a route revision before issuing any grant. Allocate revision and clear incompatible ACK state in one transaction. Never hold a transaction open while awaiting network RPCs. Read-only inspection uses the coordinator API or a consistent backup. Back up the DB and K3s state separately; do not commit DB files or credentials. WAL may help local concurrent read access if the volume supports it; it does not make SQLite a replicated database.

**Proposed hardening decisions for implementation review:** treat `resources` as canonical for per-resource observed data and `inventory_json` as a registration snapshot (or remove that duplicated snapshot in a migration). Add `acknowledgments.domain_id → domains.domain_id` as a real FK if retaining domain rows as tombstones; enforce nonnegative revisions and valid phase/operation values; index resource capability lookup only if measurements justify extracting JSON fields or adding expression indexes. Validate slot uniqueness in the serialized assignment transaction; the current JSON schema does not enforce it in SQL. Keep one current route per slot, and wait for old route withdrawal/expiry before reassigning it. Use a migration before modifying a shared schema.

For larger deployments, normalize `route_revisions` (PK `(flow_uid, revision)`), route source/target composite resource FKs and role-specific acknowledgments (include role in key if same-domain endpoints become supported); add a transactional active-slot table with unique `(target_domain, target_resource, slot)` and audit events. Consider PostgreSQL only when central multiwriter/high-availability requirements justify it. This is a future schema change, not part of the baseline diagram; a database migration alone would not solve distributed coordination or high availability.

### 5. Design patterns and programming paradigms

| Pattern / principle | Application in this project | Why / limit |
|---|---|---|
| Ports and Adapters (architectural) | MQTT, WAMP, Kubernetes, SQLite and external node ports | Keeps rule logic testable without running infrastructure. Use small Python Protocol interfaces rather than dozens of abstractions. |
| Adapter | PahoMqttClient, AutobahnWampClient, SQLiteStore | Isolate transport/library APIs. MQTT and WAMP are different plane contracts, not interchangeable transports. |
| Strategy | TimingPolicy, deterministic source selection | Swap behavior for tests or compatible future policies. One function is sufficient if there is only one strategy. |
| State machine | LightStateMachine and FlowLifecycle | Explicit legal transitions and separate lifecycle status; use enums + transition functions first rather than a subclass per state. |
| Repository | CoordinatorStore | Hide persistence; centralizes schema and consistent transaction boundaries. Not one generic repository per table. |
| Publish–Subscribe / Observer | Sensor events and local broker subscriptions | Decouples producers and consumers; does not automatically implement authorization, reliability or exactly-once delivery. |
| Dependency Injection | Pass clock, transport, policy and store at construction | Unit-test with in-memory fakes and deterministic time; simple composition roots, no DI framework. |
| Facade | DomainAgent and coordinator RPC surface | Clients see a stable control interface, not internal registry and assignment objects. Keep responsibilities delegated. |
| Factory / composition root | Load domain YAML and construct appropriate source/destination roles | Avoid duplicate A/B code. A configuration-driven factory function is enough. |
| Unit of Work / transaction boundary | Allocate revision and save ACK state atomically | Use SQLite transaction context, not a separate framework. |
| Reconciliation loop (control pattern) | Kubernetes controller plus AssignmentManager | Compare desired and observed state repeatedly; idempotent application and status reporting. |
| Lease, timeout, retry/backoff (distributed patterns) | Renewable assignments, liveness and RPC | Bound stale authority and recovery; retry only idempotent operations. No permanent grants and no hard real-time claim. |

**Do not use:** a global Singleton database or broker client, inheritance for sensor types without a proven shared behavioral contract, a generic enterprise event bus, MVC for headless services, an ORM or full DDD framework by default, Kafka, service mesh, event sourcing or consensus algorithms for the MVP. An optional dashboard may use MVC or a frontend/component architecture later, but it does not belong in the routing core.

| Programming style | Use it for | Example responsibility |
|---|---|---|
| OOP with composition | Objects that own mutable state and resource lifecycle | DomainAgent, TrafficController, SourceForwarder, SQLiteStore |
| Functional core | Stateless calculations, predicates, transformations | Validate a route, evaluate policy, select source, calculate timing, construct topics, compute next state |
| Procedural | Process bootstrap, CLI tools, configuration loading, test scripts | Start local components, run a snapshot request, execute fault-injection trial |
| Event-driven / async | MQTT arrivals, WAMP RPC, timers, health changes | React to new samples and assignments without polling sensor loops from Ubuntu |
| Declarative | Kubernetes desired IOFlow, config, policy and deployment manifests | Describe connection intent instead of imperative remote commands |

**SOLID in practice:** single responsibility (separate registry/policy/forwarder); open/closed (add timing policy without changing transport); Liskov substitution (a fake port honors the same contracts, not merely method names); interface segregation (read/write operations are narrow); dependency inversion (application services depend on ports). Prefer clear data types and tested functions to classes that merely wrap one function. Python uses conventional private attributes and validation, not Java-style getters/setters for everything.

### 6. Behavioral design and state ownership

![IOFlow lifecycle state diagram](06-flow-lifecycle.svg)

The diagram shows principal transitions, not every event/status combination. Cleanup pending is an internal operation or status reason, not a new Kubernetes phase. If an active flow becomes unauthorized, revoke and clean up before reporting a terminal denial with no effective route. A transient lack of a first sample is not a reason to continually reinstall an otherwise healthy configured route. Recovery that invalidated an assignment uses a new revision. If disabled while no route exists, no cleanup ACK is required.

#### 6.1 Example — enable Sensor B to Controller A

| Step | Collaborating objects | State or evidence |
|---|---|---|
| 1 | KubernetesController → FlowReconciler → CoordinatorPort | Valid current spec, UID/generation, cleanup finalizer persisted, fresh desired snapshot. |
| 2 | FederationCoordinator → ResourceRegistry → PolicyEvaluator → AssignmentManager / BindingResolver | Authenticated consumer, approved source export, schema, available target, slot uniqueness. |
| 3 | AssignmentManager → CoordinatorStore | Commit new revision and concrete binding before exposing any grant. |
| 4 | DomainAgent A → FederationCoordinator (poll) → DestinationMapper | Install destination allowlist and ingress subscription, await successful subscription acknowledgment, send install ACK. |
| 5 | DomainAgent B → FederationCoordinator (poll) → SourceForwarder | Coordinator grants source after valid destination ACK/lease; connect to peer Broker A, subscribe to approved B source, ACK. |
| 6 | SensorSimulator B → Broker B → SourceForwarder B → Broker A → DestinationMapper A | Current-revision envelope validated and mapped to stable local input. No central continuous relay. |
| 7 | TrafficController A → LightStateMachine A through local MQTT | Remote input affects next permitted simulated timing decision. |
| 8 | DomainAgent A → FederationCoordinator → KubernetesController | Report accepted samples and freshness; reconcile Ready and DataFresh independently. |

**Disable/delete:** stop renewal, authoritative successful polls withdraw assignment, source removes subscription/peer forwarding, destination rejects obsolete revisions and clears input. Removal ACK means effective local route removed, not receipt of a command. A timeout is not an authoritative empty assignment list. If disconnected, expiry eventually removes authority. A lost revocation notification requires the controller's own reception timeout. Only finalize Kubernetes deletion once cleanup criteria are met.

**One-shot snapshot:** CLI requester → local MQTT → Agent A → coordinator WAMP discovery and authorized snapshot → Agent B reads its fresh local cache → RPC result → Agent A → correlated local MQTT response. No AssignmentManager stream installation, no stable input change. The bounded RPC response may traverse Ubuntu; this is the one-shot exception to the direct continuous data path.

#### 6.2 Threading, asynchronous execution and concurrency

Use one asyncio event loop per agent/coordinator process for WAMP and owned mutable state. Paho callbacks may run in network threads: they transfer immutable events to a bounded queue on the event loop; they must not mutate active routes or call SQLite independently. Serialize assignment changes, local validation and expiry with one state owner. Do not await slow network I/O while holding a state lock or a database transaction. Recheck session/revision/lease after asynchronous installation steps before committing or acknowledging them. Unsubscribe or close any stale connection if completion arrives after revocation. A single coordinator writer serializes revision allocation, policy decisions and target-slot reservation. The Kubernetes reconciler is a distinct single writer of desired snapshots/status, not a second route allocator. Blocking Kubernetes SDK operations or synchronous SQLite operations must be bounded and isolated from time-critical control handling; use a serialized worker where needed.

Define per-process cancellation and shutdown: stop accepting new work, revoke/expire local grants, close MQTT/WAMP connections, and flush essential logs. Do not try to guarantee graceful shutdown on power loss; the lease is the safety bound. Bound queues, timeouts, retry rates and resource count. Drop stale samples rather than building an unbounded replay backlog.

### 7. Engineering for real-world reliability

| Risk | Required MVP design | Later expansion |
|---|---|---|
| Duplicate or reordered MQTT messages | QoS 1, non-retained observations, bounded per-route boot/sequence deduplication, reject old revision and wrong source | More extensive reordering tests and fault models |
| Central outage | Existing direct flow may continue briefly, but all grants expire; local loops continue. No centrally asserted live status when down | Redundant management service with leader election/fencing, explicit availability design |
| Sensor fails while agent is online | Distinguish process heartbeat from observation freshness; fallback locally | Multiple compatible sensors and tested failover |
| Stale authorization | Current session, full desired sync, current revisions, independent monotonic lease deadlines; both source and destination enforce expiry | Stronger identity lifecycle, per-flow broker ACL provisioning |
| Concurrent conflicting flows | Serialize slot reservation and revision persistence; deterministic choice; no overlapping effective routes | Transactional normalized slot constraints and distributed fencing if multiple coordinators |
| Credential misuse | TLS, default deny MQTT ACL and WAMP roles, peer-only ingress, authenticated identities, local actuators inaccessible remotely | Certificate rotation and secret-management service |
| Unbounded resource consumption | Small queues, rate and payload limits, measured CPU/RAM, one replica per control service | Capacity/load tests before scaling |
| Restart / persistence loss | Durable revision allocation, cold-start unverified state, new registration and fresh desired sync before regrant. DB loss fails closed | Backup restore drills, verified recovery runbook |
| Operational uncertainty | Structured logs, correlation IDs, version pinning, error categories, liveness/readiness probes | Dashboards and alerting once core is stable |

Default timing follows implementation specification §9.4: 1 s sample and poll intervals, 6 s domain liveness, 10 s desired-intent validity and maximum assignment TTL, 5 s sample-age and consumer timeout. These are engineering targets, not measured guarantees. A source must receive no grant before a current destination installation ACK; bound its lease by fresh intent and a conservative estimate of remaining destination validity. Distinguish the **upper expiry bound** used for cleanup from any **conservative remaining-validity estimate** used for new source grants. The destination always checks its own lease. A local deadline derives from the start of the corresponding poll plus the granted duration, not receipt time plus duration. On management outage the last accepted sample may precede local-only transition by up to the consumer timeout after route expiry, subject to scheduling and clock assumptions. Synchronize clocks before source-age and cross-host latency assertions.

**Security boundary:** static broker ACLs enforce identity and topic-prefix separation, not exact live-flow admission. The destination mapper is trusted and exclusively permitted to publish stable remote input. Wrong/expired flow messages may reach the peer ingress but must not be delivered to the controller. No remote light command. Neither this lab threat model nor the simulated phase transitions qualify the project as safe for actual road control.

### 8. Coding and testing roadmap

| Milestone | Shared/edge developer | Management developer | Exit test |
|---|---|---|---|
| M0 — contracts and feasibility | Agree shared value types, local topic scheme, test direct TCP and MQTT | Test Crossbar/WAMP and verify professor/provider scope | Network reachability and client/router smoke tests |
| M1 — local simulation | SensorSimulator, TrafficController, LightStateMachine, MQTT adapter | Unit tests for policy and repository with fixtures | Both PCs operate independently of Ubuntu (E1) |
| M2 — direct data | SourceForwarder and DestinationMapper with controlled temporary authorized grant | Route model, revisions, dedup/lease tests | B observation reaches A without central data relay; forbidden stable-input write fails |
| M3 — federation | Agent registration, poll, ACK, snapshot CLI | FederationCoordinator, registry, policy, SQLite, assignment lifecycle | E2 snapshot without stream; live authorized route via RPC |
| M4 — declarative flow | Stable input/status and revoke validation | IOFlow CRD, controller, finalizer, sync and status | E3 enable/revoke without process restart; idempotent reapply |
| M5 — resilience | Sensor failure, reconnect, expiry/fallback | Health, cleanup, restart and policy tests | E4a/E4b bounded fallback and recovery, no stale revision accepted |
| M6 — integration/evaluation | Repeat scripted runs, sanitize logs | Verify real external operation; collect metrics and documentation | E5 real API/provider evidence or explicit incomplete integration |

Use a common package and shared Git repository, not copied divergent Windows codebases. Document architectural decisions (direct data path, hybrid protocols, assignment owner, SQLite schema, external gate) in a short ADR log. Pull requests should have a focused responsibility, unit tests and updated contract if needed. CI should run formatting/linting, unit tests and schema checks without lab hardware; three-machine integration runs separately on the LAN. Select dependencies and lock actual working versions after smoke tests. Do not add a dashboard until E1–E4 work.

| Test level | Test targets |
|---|---|
| Unit | Immutable record validation; policy deny/allow; deterministic binding; phase legality; stale and duplicate messages; expiry using fake clock; pure transition rules |
| Component | SQLite FK and atomic revision/ACK transaction; stale session rejection; lost response/repeated ACK; Paho subscribe readiness; WAMP URI permissions |
| Contract | Same JSON fixtures validated by both developers; schema version and exact topics/URIs; unauthorized request error does not disclose resources |
| Three-machine integration | E1 independence, E2 snapshot, E3 enable/revoke, E4a sensor silence, E4b Ubuntu outage; prove direct B→A delivery with peer endpoint logs or packet capture of metadata, not payload secrets |
| Operational | Restart with stale persisted state, no automatic old-grant reuse; offline revoke with expiry; restore; negative ACL tests |

Metrics: discovery latency; time to first valid remote observation and configuration convergence; accepted/dropped count and reasons; fallback and recovery time; cleanup time. Use correlation UID/revision/session (sanitized); do not conflate successful configuration with delivery. Record median, p95, trial count and failures over repeated scripted runs. For source-to-target one-way latency, quantify clock synchronization first. This tests the federation mechanism, not congestion improvement.

### 9. Design sources, assumptions and unresolved decisions

- **SDS v0.3**, §§2–8: architecture, plane separation, information model, use cases, reliability, academic and integration gates.
- **Implementation specification v1.0**, §§5–12 and 14: module contracts, exact MQTT/WAMP messages, SQLite schema, assignment lifetime, CRD and ACL model, evaluation. The diagrams deliberately keep that physical database schema; hardening changes are identified separately.
- The supplied reference sequence is represented through the SDS mapping: centralized forwarding coordination with direct domain-to-domain data delivery. This addendum does not claim that the original reference used MQTT.

This addendum introduces illustrative class boundaries, ports, state machines, responsibility allocation and database hardening proposals. These are proposed design refinements, not previously confirmed professor requirements. There is no application source code here. This package contains six editable SVG views. No class, database, broker configuration, provider or two-host test has been implemented or executed by preparing this document. The actual broker/client versions, direct peer LAN reachability, professor's hybrid architecture approval, fixed-LAN SDI/O mapping and required Stack4Things/Crossplane operation remain unresolved. Keep the existing SDS and implementation specification; agree on any change to schema/module ownership before coding.


## Typed design reference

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

### 01-shared-domain-model

**DomainIdentity**

```text
+ domainId: str
+ brokerId: str
```

**ResourceDescriptor**

```text
+ domainId: str
+ resourceId: str
+ kind: ResourceKind
+ capability: str
+ schema: str
+ topic: str?
+ slot: str?
+ exportAllowed: bool
```

**IOFlowSpec**

```text
+ uid: str
+ generation: int
+ enabled: bool
+ sourceSelector: Selector
+ targetRef: TargetRef
+ maxAgeSeconds: int
+ failurePolicy: FailurePolicy
```

**RouteBinding**

```text
+ uid: str
+ generation: int
+ revision: int
+ sourceKey: ResourceKey
+ targetDomain: str
+ targetSlot: str
+ sourceTopic: str
+ ingressTopic: str
+ peerEndpoint: Endpoint
+ schema: str
+ maxAgeSeconds: int
```

**Assignment**

```text
+ binding: RouteBinding
+ role: Role
+ leaseSeconds: int
```

**ActiveAssignment**

```text
- assignment: Assignment
- deadlineMonotonic: float
- sessionId: UUID
+ isValid(now: float): bool
+ renew(grant: Assignment): None
```

**Observation**

```text
+ domainId: str
+ resourceId: str
+ bootId: UUID
+ sequence: int
+ observedAt: datetime
+ vehicleCount: int
+ trafficDensity: Density
+ schema: str
```

**RouteEnvelope**

```text
+ flowUid: str
+ assignmentRevision: int
+ targetDomain: str
+ targetSlot: str
+ observation: Observation
```

**Ack**

```text
+ uid: str
+ revision: int
+ sessionId: UUID
+ role: Role
+ operation: Operation
+ result: AckResult
+ reason: str?
```

**FlowStatus**

```text
+ uid: str
+ observedGeneration: int
+ assignmentRevision: int
+ phase: FlowPhase
+ boundSource: str?
+ reason: str?
+ configured: bool
+ dataFresh: bool
+ cleanupComplete: bool
```

### 02-edge-class-diagram

**SensorSimulator**

```text
- profile: SensorProfile
- bootId: UUID
- sequence: int
+ sample(): Observation
+ run(): None
```

**MessagingPort**

```text
+ publish(topic: str, payload: bytes): None
+ subscribe(topic: str, handler: Handler): None
+ unsubscribe(topic: str): None
```

**TrafficController**

```text
- localReading: Observation?
- remoteReading: RouteEnvelope?
- currentFlowRevision: int?
+ onLocal(obs: Observation): None
+ onRemote(envelope: RouteEnvelope): None
+ onRevoke(uid: str, revision: int): None
+ decide(now: float): Decision
```

**TimingPolicy**

```text
+ decide(local: Observation?, remote: Observation?, limits: TimingLimits): Decision
```

**Clock**

```text
+ monotonic(): float
+ utcNow(): datetime
```

**LightStateMachine**

```text
- phase: Phase
- phaseStarted: float
- nextDuration: int?
+ requestDuration(seconds: int): None
+ tick(now: float): Phase
```

**DomainAgent**

```text
- sessionId: UUID?
- activeGrants: GrantMap
- latestLocal: Map[str, Observation]
- inventory: Inventory
+ register(): None
+ poll(): PollResponse
+ applyAssignments(response: PollResponse): None
+ reportHealth(): HealthReport
+ getSnapshot(resourceId: str): Observation
```

**SourceForwarder**

```text
- activeRoutes: GrantMap
- peerClients: Map[str, MessagingPort]
+ installSource(assignment: Assignment): None
+ remove(uid: str, revision: int): None
+ onObservation(obs: Observation): None
+ expire(now: float): None
```

**DestinationMapper**

```text
- activeRoutes: GrantMap
- dedupWindow: DedupWindow
+ installDestination(assignment: Assignment): None
+ accept(topic: str, envelope: RouteEnvelope, now: float): bool
+ revoke(uid: str, revision: int): None
+ expire(now: float): None
```

**FederationPort**

```text
+ register(inventory: Inventory): Registration
+ poll(health: HealthReport): PollResponse
+ ack(ack: Ack): None
+ discover(selector: Selector): Inventory
+ snapshot(ref: ResourceKey, requestId: UUID): SnapshotReply
```

**PahoMqttClient**

```text
- boundedQueue: Queue[Message]
- client: PahoClient
+ connect(): None
+ close(): None
+ publish(topic: str, payload: bytes): None
+ subscribe(topic: str, handler: Handler): None
+ unsubscribe(topic: str): None
```

**AutobahnWampClient**

```text
- session: WampSession?
- timeout: float
+ call(uri: str, args: Json): Json
+ registerRpc(uri: str, fn: RpcHandler): None
+ connect(): None
+ close(): None
```

### 03-management-class-diagram

**KubernetesController**

```text
- namespace: str
- instanceId: UUID
+ listFlows(): List[Flow]
+ ensureFinalizer(flow: Flow): None
+ sync(): None
+ patchStatus(flow: Flow, state: FlowStatus): None
```

**FlowReconciler**

```text
+ buildSnapshot(flows: List[Flow]): FlowSnapshot
+ compareStatus(current: FlowStatus?, observed: FlowStatus): bool
+ canFinalize(state: FlowStatus): bool
```

**KubernetesPort**

```text
+ list(): List[Flow]
+ get(uid: str): Flow?
+ patchFinalizer(flow: Flow, add: bool): None
+ patchStatus(flow: Flow, state: FlowStatus): None
```

**CoordinatorPort**

```text
+ sync(snapshot: FlowSnapshot): List[FlowStatus]
```

**KubernetesClient**

```text
+ list(): List[Flow]
+ get(uid: str): Flow?
+ patchFinalizer(flow: Flow, add: bool): None
+ patchStatus(flow: Flow, state: FlowStatus): None
```

**WampCoordinatorClient**

```text
+ sync(snapshot: FlowSnapshot): List[FlowStatus]
```

**FederationCoordinator**

```text
- authenticatedSessions: Map[str, Session]
+ register(domain: str, inventory: Inventory): Registration
+ discover(requester: str, selector: Selector): Inventory
+ snapshot(requester: str, ref: ResourceKey, requestId: UUID): SnapshotReply
+ poll(domain: str, health: HealthReport): PollResponse
+ ack(domain: str, ack: Ack): None
+ syncIntents(snapshot: FlowSnapshot): List[FlowStatus]
```

**ResourceRegistry**

```text
- observedHealth: Map[str, HealthReport]
- sessions: Map[str, Session]
+ register(domain: str, inventory: Inventory): Registration
+ heartbeat(domain: str, health: HealthReport): None
+ discover(requester: str, selector: Selector): Inventory
```

**PolicyEvaluator**

```text
- approvedAllowlist: Set[Permission]
+ canRead(producer: str, consumer: str, resource: ResourceDescriptor): bool
+ canBind(source: ResourceKey, target: str, slot: str): bool
```

**AssignmentManager**

```text
- effectiveRoutes: Map[str, RouteBinding]
- leaseBounds: LeaseBounds
+ syncIntents(snapshot: FlowSnapshot): List[FlowStatus]
+ poll(domain: str): PollResponse
+ ack(domain: str, ack: Ack): None
+ sweep(now: float): None
```

**CoordinatorStore**

```text
+ loadRegistry(): List[Registration]
+ loadFlows(): List[StoredFlow]
+ saveRegistration(record: Registration): None
+ commitRouteAndAcks(flow: StoredFlow, acks: List[Ack]): None
```

**ExternalResourcePort**

```text
+ getNode(externalId: str): Node?
+ listNodes(): List[Node]
```

**BindingResolver**

```text
+ resolve(selector: Selector, resources: Inventory): Inventory
+ chooseEligibleSource(candidates: Inventory): ResourceKey?
+ checkSlotConflict(target: TargetRef): bool
```

**FlowLifecycle**

```text
+ transition(state: FlowState, event: FlowEvent): FlowState
+ nextAction(state: FlowState, health: HealthReport): FlowAction
```

**SQLiteStore**

```text
- connection: Connection
- transaction: Transaction?
+ loadRegistry(): List[Registration]
+ loadFlows(): List[StoredFlow]
+ saveRegistration(record: Registration): None
+ commitRouteAndAcks(flow: StoredFlow, acks: List[Ack]): None
```

**Stack4ThingsAdapter**

```text
+ getNode(externalId: str): Node?
+ listNodes(): List[Node]
```

### 05-logical-er

**Domain**

```text
PK domainId: str
brokerEndpoint: Endpoint
session: UUID?
```

**IoTResource**

```text
PK domainId: str
PK resourceId: str
capability: str
schema: str
kind: ResourceKind
slot: str?
```

**FederationPolicy**

```text
producerDomain: str
consumerDomain: str
selector: Selector
snapshot: bool
stream: bool
```

**ActiveGrant**

```text
key uid: str
key revision: int
key domain: str
role: Role
deadline: float
session: UUID
```

**RouteBinding**

```text
key uid: str
key revision: int
sourceKey: ResourceKey
target: TargetRef
peerEndpoint: Endpoint
sourceTopic: str
ingressTopic: str
```

**IOFlow**

```text
PK uid: str
generation: int
sourceSelector: Selector
targetRef: TargetRef
enabled: bool
```

**Acknowledgment**

```text
PK uid: str
PK revision: int
PK domain: str
PK operation: Operation
session: UUID
result: AckResult
```

### Proposed integration types

```text
BoardMapping
+ source: ResourceKey
+ providerScope: str
+ managedUid: str
+ externalBoardId: str

BoardEvidence
+ mapping: BoardMapping
+ verifiedAtMonotonic: float
+ live: bool
+ reason: str?

BoardVerifier
- mappings: Map[ResourceKey, BoardMapping]
+ verify(mapping: BoardMapping): BoardEvidence
+ eligible(source: ResourceKey, now: float): bool
+ remainingSeconds(source: ResourceKey, now: float): int
```

These management-only types extend the design without introducing new external API kinds. BoardVerifier reads provider observations and ExternalResourcePort. ResourceRegistry uses it to filter disclosure. AssignmentManager uses it before granting and renewing. A mapping change invalidates the old route revision. RouteEnvelope contains no provider credentials or board proof.
