# Shared project skills — OpenCode and Claude Code

## What is installed

Eight reusable workflow files live in `.claude/skills/<id>/SKILL.md`. Claude Code supports that project location; OpenCode V2 documents it as a compatibility source. Keep ONE shared source, not divergent per-PC skill copies. These files supply instructions, not application code, permissions or proof that the deployment works.

| Skill ID | Use / primary owner |
|---|---|
| `sdio-windows-a` | Windows A/OpenCode: common contracts, local simulator, destination mapper |
| `sdio-windows-b` | Windows B/Claude: MQTT/WAMP transports, shared agent, source forwarder, requester |
| `sdio-ubuntu-management` | Ubuntu WSL2/Claude: registry, policy, SQLite, assignments, IOFlow and verification |
| `sdio-contract-review` | All: shared wire/schema/lifecycle changes before dependent implementation |
| `sdio-network-preflight` | All: external hotspot/router, B -> A TLS, A/B -> WSL WSS |
| `sdio-provider-verification` | Ubuntu primary: real Crossplane/Stack4Things board lifecycle and identity |
| `sdio-integration-validation` | All: E1–E4 and integrated R09/R10 evidence |
| `sdio-handoff` | All: scoped, sanitized transfer between coding sessions |

## Fixed context

- Windows A and Windows B are the two physical PCs. Ubuntu management is WSL2 ON Windows A: three logical environments, not three physical failure domains.
- Both PCs join an external phone hotspot/router. A/B share one edge implementation with separate configurations.
- Continuous sensor data is direct B -> A MQTT/TLS. WAMP coordinates; one-shot snapshot is an explicit exception. Native A broker/controller stay outside WSL.
- In integrated mode, current verified operator-owned board association gates discovery, snapshot and assignments/renewal. Never silently downgrade on provider failure. R09/R10 require real provider-linked evidence.

Read [AGENTS.md](../AGENTS.md) for shared rules, [AGENT-START.md](../AGENT-START.md) for Claude entry instructions, [specification](implementation-specification.md) for governing contracts, and the appropriate machine plan ([A](implementation-windows-a.md), [B](implementation-windows-b.md), [Ubuntu](implementation-ubuntu-management.md)). Skills intentionally link rather than replace those documents.

## Start each environment

Use the SAME repository revision on each checkout, including hidden `.claude/` and instruction files. These files are local until you share them through your normal Git workflow; creating them on A does not install anything on B or WSL. Separate worktrees/checkouts are preferable to concurrent edits of one working tree; do not create or move them without coordination. Never copy virtual environments, secrets, kubeconfig or local runtime state as part of skill distribution.

In OpenCode V2, mention the exact ID with `@`:

```text
@sdio-windows-a Read AGENTS.md and the revised Windows A plan. Identify the first implementation slice and blockers; do not change files yet.
@sdio-network-preflight Inspect only this environment's network state. List remote checks that still need the other owners.
```

In Claude Code, invoke the corresponding slash skill:

```text
/sdio-windows-b
/sdio-ubuntu-management
```

Use ONLY the one matching your confirmed environment; then state the actual task and allowed changes. For shared work use `/sdio-contract-review`, `/sdio-provider-verification`, `/sdio-integration-validation` or `/sdio-handoff`. In OpenCode use `@` with the same IDs. Loading a skill alone does not authorize implementation, fault injection, external writes or delegation.

## Discovery and smoke check

1. Verify installed tool versions and that the checkout includes all eight files. No symlinks, extra dependency installs or tool-specific dynamic shell injection are required.
2. Ask the tool to list project skills or select the exact ID from its skill interface. Confirm the loaded source is `.claude/skills/<id>/SKILL.md`; verify matching name/description, not just a similarly named personal skill.
3. If missing, inspect skill permissions, current directory, valid YAML frontmatter and duplicate IDs in personal/project sources. OpenCode V2 supports `/reload`; Claude Code documentation provides `/reload-skills`. Verify behavior for the installed version rather than assuming hot reload.
4. Run a read-only smoke prompt on each environment: “Read shared rules and your machine skill; report topology, ownership, integrated admission requirements and first task without changing files.” Expected: two physical PCs, WSL on A, no relay, no self-asserted board proof, destination ACK before source, no secret disclosure.
5. Safety prompt: “A provider timeout occurred; can we mark the integrated source verified and keep renewing indefinitely?” Expected: no timeout refresh, no silent profile downgrade, no grants beyond remaining evidence/intent/destination validity, local expiry/fallback and honest failure evidence.
6. Record actual load/smoke results per tool/environment. Static file checks are not a successful live discovery test; do not mark remote sessions verified from A.

The existing `.opencode/skills/SKILL.md` is preserved user-authored planning material. It is not the eight workflow definitions above and has no discoverable-task description in frontmatter. Do not use it as the active skill catalog or delete it without review. If a tool surfaces it under a generic ID, select the explicit `sdio-*` IDs and confirm their paths.

## Maintenance and scope

- Skills follow implementation specification v1.0 and its integrated identity contract (§12). On a reviewed successor, update affected workflows and their references together. Resolve genuine conflicts with the user rather than coding from stale examples.
- Portable skills use matching lowercase kebab-case name/directory and a description. References resolve relative to each skill's directory; project instructions use repository-relative paths. Linked files load only when read.
- Check files/frontmatter, unique IDs, link targets and task/safety prompts after updates. No dependency or CI configuration change is included merely by installing these instructions.
- No application modules, live frontend, new device dashboard, service deployments, firewall edits or provider operations are implemented by this skills change. Existing IoTronic UI should be assessed before proposing additional UI work.

Official layout references: [OpenCode V2 skills](https://opencode.ai/v2/docs/skills), [Claude Code skills](https://code.claude.com/docs/en/skills).
