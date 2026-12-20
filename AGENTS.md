# AGENTS.md — shared rules for every coding session

> Status: DRAFT. Owner: Windows A. Must be reviewed by the Windows B and Ubuntu owners before it is treated as approved.

## Topology (fixed)

THREE logical environments on TWO physical PCs, joined by an external phone hotspot/router:

| Logical environment | Physical host | Tool | Role |
|---|---|---|---|
| Windows A / Intersection A | PC 1 | OpenCode | Destination; shared/local simulation; `common/`, packaging, sensor/light/controller, `input_mapper.py` |
| Windows B / Intersection B | PC 2 | Claude Code | Source; shared edge transport/agent (`mqtt_client`, `wamp_client`, `agent`, `forwarder`, `request`) |
| Ubuntu manager | WSL2 **on PC 1 (Windows A)** | Claude Code | Coordinator, SQLite, Crossbar, Kubernetes/K3s, IOFlow, `federation/`, `sdio/` |

- Both Windows environments run native local brokers and the SAME edge code with separate configuration. No domain forks, no `AgentB` subclass, no second simulator.
- Ubuntu coordinates over WAMP (authenticated WSS). Continuous MQTT/TLS observations travel directly B -> A.
- Ubuntu is NOT a continuous data relay. No third project MQTT broker on Ubuntu. Never silently add a relay.
- Hotspot clients may be isolated from each other: test peer reachability, never assume it. Localhost success on A is not a multi-host pass.

## Ownership and contracts

- Change only files your environment owns. Propose changes to others' modules instead of editing them.
- Shared models, MQTT topics, WAMP payloads/URIs, database schema and IOFlow semantics change only through a reviewed contract change (use the `sdio-contract-review` skill). One reviewed contract revision is used across all sessions.
- Do not silently change schemas, topics or lease semantics.

## Safety

- Respect Plan mode and tool permissions. Skills do not grant authorization.
- Ask before firewall, port forwarding, WSL networking, service or other system changes. Never disable TLS validation or firewalls globally.
- Keep credentials, private keys, kubeconfig, local configs and raw private logs out of Git. Use sanitized fixtures and `*.example.*` configs.
- Do not stage, commit, push or overwrite others' work unless the user asks.

## Evidence

- Distinguish proposed commands, verified commands and measured results.
- Label evidence as mock, same-host or real multi-host. Never report planned targets as measurements.
- Measure cross-host latency only after checking clock skew.
- If a referenced document or source does not exist, say so; do not invent it.

## Where to read next

- Skills catalog and invocation: [docs/skills-guide.md](docs/skills-guide.md)
- Architecture/contract references (when present): `docs/implementation-specification.md`, `docs/detailed-software-design.md`
