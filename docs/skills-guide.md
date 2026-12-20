# Skills guide

Project skills live in one checked-in location, `.claude/skills/<id>/SKILL.md`. Claude Code discovers it natively; OpenCode documents `.claude/skills` as a project compatibility location. Do not duplicate these IDs in `.opencode/skills` or personal/global skill directories.

Skills hold task-specific procedures only. The always-needed rules are in [AGENTS.md](../AGENTS.md). Skills never grant authorization or override Plan mode or tool permissions.

## Catalog

| ID | Use when | Typical owner |
|---|---|---|
| [sdio-contract-review](../.claude/skills/sdio-contract-review/SKILL.md) | Before changing shared models, MQTT topics, WAMP payloads/URIs, DB schema or IOFlow semantics | All (reviewer) |
| [sdio-network-preflight](../.claude/skills/sdio-network-preflight/SKILL.md) | Hotspot/router setup, failed peer connections, WSL WSS exposure | Windows A + Ubuntu |
| [sdio-windows-a](../.claude/skills/sdio-windows-a/SKILL.md) | Shared contracts, packaging, local simulation, destination input mapper | Windows A |
| [sdio-windows-b](../.claude/skills/sdio-windows-b/SKILL.md) | MQTT/WAMP adapters, shared domain agent, source forwarder, snapshot requester | Windows B |
| [sdio-ubuntu-management](../.claude/skills/sdio-ubuntu-management/SKILL.md) | Coordinator, SQLite, Crossbar, IOFlow reconciler, board eligibility, K3s | Ubuntu |
| [sdio-provider-verification](../.claude/skills/sdio-provider-verification/SKILL.md) | Crossplane / Stack4Things provider and virtual-board lifecycle (R09/R10) | Ubuntu |
| [sdio-integration-validation](../.claude/skills/sdio-integration-validation/SKILL.md) | E1–E4, R09–R10, security negatives, demonstrator evidence | All |
| [sdio-handoff](../.claude/skills/sdio-handoff/SKILL.md) | Transferring work between sessions | All |

## Invocation

- Claude Code: `/sdio-contract-review` (or another ID).
- OpenCode: mention `@sdio-contract-review` (or another ID).

## Authoring rules

- Directory name = frontmatter `name`, lowercase kebab-case; a clear `description`.
- Plain Markdown workflow with sections Preconditions, Workflow, Safety, Output.
- No Claude-only features (shell injection, `$ARGUMENTS`, tool names, forked context, permission frontmatter).
- Links resolve relative to the skill's own directory; no absolute user paths.

## Verification

Static checks (frontmatter, unique IDs, kebab-case, local link targets, no absolute paths, required docs):

```powershell
python scripts/check_skills.py
```

Still to verify by hand on each installed tool version (record results here):

| Environment | Tool/version | All eight IDs discovered | Read-only skill tested | Date |
|---|---|---|---|---|
| Windows A | OpenCode | not yet verified | | |
| Windows B | Claude Code (desktop app) | yes, all eight listed | not yet | 2026-12-16 |
| Ubuntu (WSL2 on A) | Claude Code | not yet verified | | |

Each skill should also be tested once with a normal case and once with a failure/safety case, confirming it does not invent success, act outside authorization, or confuse physical hosts with logical environments.
