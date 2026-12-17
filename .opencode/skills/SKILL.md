# Documentation and reusable agent skills plan

## Purpose and status

Plan repository documentation and reusable workflows for Windows A (OpenCode), Windows B (Claude Code), and Ubuntu management (Claude Code in WSL2 on Windows A). This document is a plan, not installed skills or completed application documentation. Repository changes require leaving Plan mode.

Fixed topology: THREE logical environments, TWO physical PCs, external phone hotspot/router. Both Windows environments run native local brokers and the same edge code with separate configuration. Ubuntu coordinates over WAMP; continuous MQTT/TLS observations travel directly B -> A. Ubuntu is not a continuous data relay.

## 1. Documentation architecture

Create or complete during implementation:

| File | Purpose | Owner |
|---|---|---|
| README.md | Project purpose, actual implementation status, topology, prerequisites and reading/startup order | Windows A |
| AGENTS.md | Short always-read topology, ownership, contract approval, safety and evidence rules | Windows A, reviewed by all |
| SKILL.md | Direct OPENCODE sessions to read AGENTS.md and the relevant machine/runbook; avoid copying all rules | Windows A |
| docs/topology-and-networking.md | Actual hotspot/router, addresses, client isolation tests, selected WSL exposure, firewall/TLS and clock assumptions | Windows A + Ubuntu |
| docs/setup-windows.md | Reusable native setup and A/B config differences | Windows A + Windows B |
| docs/setup-ubuntu.md | WSL/systemd/K3s/Crossbar setup, resources, persistence and chosen LAN exposure | Ubuntu |
| docs/contracts.md | Index shared models/fixtures/topics/RPCs and explain wire/internal mapping; link to specification rather than duplicate it | Windows A + all reviewers |
| docs/runbook.md | Component startup/stop, health checks, troubleshooting and exact fault scope | All owners |
| docs/experiment-protocol.md | E1–E4 steps, evidence, actual repetitions, timing definitions and pass criteria | Ubuntu + both Windows owners |
| docs/security.md | Role matrix, trusted mapper boundary, secrets, TLS, firewall and negative checks | All owners |
| docs/recovery.md | Service/WSL restart, durable revision recovery, SQLite/K3s backup, DB-loss fail-closed procedure | Ubuntu |
| docs/adr/ | Short approved decisions and changes, including hybrid protocols and WSL exposure | Decision owner |
| docs/skills-guide.md | Skill catalog, tool-specific invocation, prerequisites and output requirements | Windows A |
| crossplane/README.md | Real provider/API investigation and evidence, or explicit incomplete integration | Ubuntu |

Keep docs/implementation-specification.md and docs/detailed-software-design.md as architectural/contracts references. Update them only for reviewed decisions; clearly distinguish proposed commands, verified commands and measured results. Record missing SDS/reference/diagram sources rather than inventing them.

## 2. Shared skills location and portability

Proposed single checked-in source:

```text
.claude/skills/
  sdio-contract-review/SKILL.md
  sdio-network-preflight/SKILL.md
  sdio-windows-edge/SKILL.md
  sdio-ubuntu-management/SKILL.md
  sdio-integration-validation/SKILL.md
  sdio-handoff/SKILL.md
```

Claude Code discovers project .claude/skills. OpenCode V2 documents .claude/skills as a project compatibility location. Verify discovery on all installed versions before relying on it; avoid duplicate skill IDs in .opencode/skills or personal/global directories.

Each skill has matching lowercase kebab-case directory/name and a clear description. Use common Markdown workflows and explicit file reads. Do not rely on Claude-only shell injection, argument substitutions, tool names, forked contexts or permission frontmatter for portable behavior. Skills do not grant authorization or override Plan mode/tool permissions.

Invocation after installation and discovery verification:
- OpenCode: mention @sdio-contract-review (or the relevant ID).
- Claude Code: /sdio-contract-review (or the relevant ID).

The always-needed topology belongs in AGENTS.md/CLAUDE.md, not only in optional skills. Skills contain task-specific procedures and refer to versioned documentation. References inside SKILL.md must resolve from its own directory; use verified relative paths to repository docs and do not hardcode this user's absolute Windows path.

## 3. Skill catalog and required behavior

### sdio-contract-review
Use before changing common models, MQTT topics, WAMP payloads, database schema or IOFlow semantics.
1. Read governing specification sections and changed fixtures.
2. Identify affected owners, wire/internal differences and compatibility impact.
3. Check poll-start lease timing, session/revision fencing, removal ACKs, UID safety and destination-before-source ordering.
4. Propose contract/test/migration changes for review before dependent work.
Output: proposed change, affected modules, compatibility, tests and approval required.

### sdio-network-preflight
Use for hotspot/router setup, failed peer connections or WSL WSS exposure.
1. Identify logical environment, external access point and current addresses.
2. Inspect read-only network state; check B -> A peer TCP/TLS and both Windows -> Ubuntu WSS.
3. Inspect selected WSL exposure, Windows/Hyper-V firewall and certificate names; localhost success is not a multi-host pass.
4. Check client isolation, DHCP changes, hotspot power saving and clock skew.
5. Propose scoped fixes; ask before firewall, forwarding or system changes.
Output: actual topology, check results, blocker and safe proposed fix. Never disable TLS/firewalls globally or silently add a relay.

### sdio-windows-edge
Use for native broker, local simulator, agent, mapper or forwarder work.
1. Confirm A/B configuration and module owner; use shared code, no domain forks.
2. Read relevant machine plan and adapter/model contracts.
3. Preserve local independence, bounded queues and asyncio-owned route state.
4. Validate role-specific permissions, current revision, freshness and expiry.
5. Run relevant pure/component tests and document real LAN tests separately.
Output: changes, tests, environment and remaining integration needs.

### sdio-ubuntu-management
Use for coordinator, SQLite, Crossbar, IOFlow reconciliation or management deployment.
1. Confirm WSL-on-A topology, chosen exposure and resource/persistence assumptions.
2. Preserve one route allocator/writer, durable revisions, bounded grants and finalizer-before-grant behavior.
3. Use reviewed versioned migrations; do not await network work in transactions.
4. Verify current session ACKs, intent freshness and restart fail-closed tests.
5. Propose deployment/system mutations explicitly; protect credentials and kubeconfig.
Output: changes, tested conditions, deployment implications and blockers.

### sdio-integration-validation
Use for E1–E4, security negatives and demonstrator evidence.
1. Confirm matching contract/code versions, credentials provisioned privately and clocks checked.
2. Present exact fault action and obtain approval before disrupting services/connectivity.
3. Run only implemented scenarios; classify mocks/same-host/real multi-host evidence.
4. Isolate management faults by stopping Ubuntu services/WSL, not Windows A. Label A shutdown or shared network loss as compound faults.
5. Capture sanitized route-correlated evidence, fallback/expiry/recovery and actual failed trials.
Output: scenario, actual action, observed results, metrics, pass/fail and limitations. Never claim planned targets as measurements.

### sdio-handoff
Use when transferring work among the three coding sessions.
1. Record logical environment, branch/commit, dirty/untracked state and module ownership.
2. Summarize changed contracts, tested commands, outcomes and remaining work.
3. Name the next owner, dependencies and pending user decisions.
4. Exclude credentials/private logs; do not stage, commit, push or overwrite work merely to generate a handoff.
Output: concise portable handoff that another session can use without chat history.

## 4. Authoring template

```markdown
---
name: sdio-contract-review
description: Review SDIO shared schemas, topics, RPCs and lifecycle changes before implementation across Windows A, Windows B and Ubuntu WSL2.
---

## Preconditions
Read the shared rules, relevant authoritative documentation and current changes.

## Workflow
Use the reviewed steps in this plan; keep tool calls and paths portable.

## Safety
Respect active planning/permissions and module ownership. Ask before unapproved system changes.

## Output
Report evidence, compatibility, tests, blockers and next owner.
```

## 5. Delivery order and acceptance

1. Windows A drafts shared rules, documentation index and skill skeletons; each owner reviews its workflows.
2. Document and verify actual networking before writing runnable networking examples.
3. Implement contracts/tests; document commands only when their entry points exist.
4. Install skills in the repository in implementation mode, then verify the same six IDs are discoverable on all sessions. Test at least one read-only skill in each tool and check the loaded content/source.
5. Test each skill with a normal case and a failure/safety case. Confirm it does not invent success, mutate outside authorization or conflate physical hosts and environments.
6. Add lightweight CI checks for required docs, valid SKILL.md frontmatter, unique IDs and existing local reference targets. Use Git history for changes; update docs with the implementation milestone.

Acceptance: shared instructions agree, links resolve, installed commands match tested environments, no secrets are present, skills load in both tools, and actual operational claims have evidence.

