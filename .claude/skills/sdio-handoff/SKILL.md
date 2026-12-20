---
name: sdio-handoff
description: Prepare a sanitized, evidence-based SDIO implementation handoff between Windows A OpenCode, Windows B Claude Code and Ubuntu WSL2 Claude Code without losing ownership or contract context.
---

# SDI/O workstream handoff

Read [shared rules](../../../AGENTS.md), [skills guide](../../../docs/skills-guide.md), and the destination owner's [A](../../../docs/implementation-windows-a.md), [B](../../../docs/implementation-windows-b.md), or [Ubuntu](../../../docs/implementation-ubuntu-management.md) plan.

## Workflow

1. Identify sender/receiver environment and tool. Reiterate three logical environments on two PCs, Ubuntu WSL2 on A and external phone/router only where relevant to the task. Do not infer remote execution/access.
2. Inspect Git state non-destructively: branch/commit if present, changed/untracked files and changes made by this session. A repository without commits has no valid HEAD to quote. Preserve user work; generating a handoff does not authorize staging, commits, pushes or copying private configs.
3. List owned changed modules, current shared contract version/commit, changed interfaces and migrations, peer dependencies and explicit approvals still needed. Link current repository docs rather than inaccessible per-user absolute plan paths. Treat intended commands as proposed until entry points exist and were tested.
4. Summarize actual tests with environment/profile and outcome, versus proposed/not-run checks. Include known failures, evidence paths sanitized for sharing and clock assumptions. Do not describe isolated/mocked tests as R09/R10 completion.
5. State next smallest task for the recipient and files they may own; warn about conflicts, untracked work and pending shared changes. Do not launch agents, alter another workstream or silently expand scope.
6. Remove credentials, tokens, private keys, kubeconfig, registration codes and raw secret-bearing logs. Retain only necessary sanitized identity correlation. Distinguish a known provider/board association from proof of physical observation origin.

## Output template

```text
From / to:
Environment and verified access:
Branch / commit (or no commits):
Contract version and profile:
Files changed by this session:
Interface / schema / migration impact:
Tests actually run (environment, result):
Not-run checks / blockers:
Sanitized evidence:
Next owner / smallest task:
Approval required / restoration state:
```
