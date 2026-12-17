# Claude Code entry point

Read `AGENTS.md` in full before project work. It contains the shared topology, ownership, contract, safety and evidence rules for both Claude Code and OpenCode.

Then read `docs/skills-guide.md` and the machine plan for your confirmed environment:
- Windows B: `docs/implementation-windows-b.md`; use `/sdio-windows-b`.
- Ubuntu WSL2 on Windows A: `docs/implementation-ubuntu-management.md`; use `/sdio-ubuntu-management`.
- If working on Windows A by explicit agreement: `docs/implementation-windows-a.md`; use `/sdio-windows-a`.

Project skills live in `.claude/skills/`. Confirm each skill's source and availability before relying on automatic discovery. A skill is a workflow, not permission to change another environment or bypass approval. Do not copy separate implementations for A and B or launch autonomous parallel agents without explicit user authorization.
