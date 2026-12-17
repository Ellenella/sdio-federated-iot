# Project instructions for coding agents

## Fixed topology and objective

Build SDI/O resource federation across autonomous smart-traffic domains, extending the supplied work. Traffic is the demonstration, not a traffic-optimization claim.

| Environment | Host / tool | Responsibility |
|---|---|---|
| Windows A / intersection-a | Physical PC A, OpenCode | Native Mosquitto A, local edge application, destination mapping, shared contracts |
| Windows B / intersection-b | Physical PC B, Claude Code | Native Mosquitto B, local edge application, shared transports/agent, source forwarding |
| Ubuntu management | WSL2 ON PC A, Claude Code | K3s, Crossbar, coordinator, SQLite, reconciler, Crossplane/Stack4Things integration |

These are THREE logical environments on TWO physical PCs. Both PCs connect to an external phone hotspot/router. Do not infer the current environment from the repository path or tool alone; confirm it before machine-specific operations.

## Read before implementation

1. `docs/implementation-specification.md` (v1.0 or its reviewed successor): serialized contracts and acceptance, especially §12 integrated admission.
2. `docs/detailed-software-design.md`: internal responsibilities and diagrams 01–06 in `docs/`.
3. The relevant `docs/implementation-windows-a.md`, `docs/implementation-windows-b.md`, or `docs/implementation-ubuntu-management.md`.
4. `docs/skills-guide.md`: select task workflows from `.claude/skills/` (shared with OpenCode).

The specification governs wire formats; diagrams use illustrative internal names. Read current files instead of treating chat history, old plans, or examples as implemented facts. Use `docs/implementation-windows-b.md` as the B entry point; retain `docs/implementation-windows-b_claude` as supplied material. Flag meaningful conflicts rather than silently combining incompatible instructions.

## Ownership

- A: packaging, `common/`, `domain/{sensor,light,traffic_controller,input_mapper}.py`, A configuration and tests.
- B: `domain/{mqtt_client,wamp_client,agent,forwarder,request}.py`, B configuration and tests. Both Windows environments use the SAME edge code, not A/B forks.
- Ubuntu: `federation/`, `sdio/`, `integrations/stack4things/`, management config, Kubernetes/Crossplane artifacts and tests.
- Paths under `src/sdio_federated_iot/` are intended modules, not proof they exist. Coordinate cross-owner edits and review shared contract changes before dependent work.

## Non-negotiable boundaries

- Continuous data: Sensor B -> Broker B -> Agent B -> Broker A -> Agent A -> stable local input -> Controller A. Ubuntu coordinates over WAMP; an authorized one-shot snapshot is the explicit data-path exception.
- Kubernetes owns IOFlow intent. The coordinator alone allocates effective routes/revisions. Crossplane reconciles external infrastructure; IOFlow is NOT a Crossplane managed resource.
- Local export plus default-deny policy are required. Integrated admission additionally requires current verified operator-owned board mapping (§12). Isolated tests must be labelled and cannot satisfy R09/R10; never silently downgrade.
- Verify destination installation ACK before source grant. Enforce session/revision fencing, fresh input, bounded queues and independent monotonic expiry. Deadline is poll-start + granted duration, not response-arrival + duration.
- Cap integrated grants by remaining verification lifetime as well as intent/destination validity. Provider calls never enter the per-observation MQTT path. No permanent grants from cached evidence.
- Broker prefix ACLs are not exact live-flow authorization; the trusted mapper enforces admission. No remote light commands. Keep local loops running during management failure.

## Safety, scope and evidence

- Preserve existing/untracked work. Do not reset, delete, commit or push without authorization. Do not spawn subagents unless the user explicitly requests delegation; these skills do not authorize it.
- Inspect versions, commands and scope before running them. Ask before unapproved installations, firewall/routing changes, service disruption, provider writes, deletion or credential changes. No broad cleanup scripts, direct database repair or world-readable kubeconfig.
- Keep secrets, kubeconfig contents, private keys, registration codes and raw credential-bearing logs out of Git and responses. Sanitize identity/session correlation where appropriate.
- Test hotspot client isolation and B -> A TLS plus BOTH Windows -> WSL WSS. Example hostnames/ports are not verified endpoints. Never disable TLS verification or the firewall globally.
- Stop only the intended service for fault tests. Stopping WSL also loses its S4T/verification services; powering off PC A additionally loses native destination A. Label these distinct faults.
- Separate unit/mock, local integration, real LAN and integrated provider evidence. Report actual tests, failures, clock assumptions and blockers; planned targets are not results. Flow deletion must not delete its board.
- No extra device-management dashboard, central MQTT relay, reverse-flow MVP, dynamic ACL subsystem, SDN or HA expansion without approval. Evaluate existing IoTronic UI before proposing presentation work.
