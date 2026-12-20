"""Static checks for project docs and agent skills (stdlib only).

Checks: required docs exist; every .claude/skills/<id>/SKILL.md has valid
frontmatter whose name matches its kebab-case directory and a description;
skill IDs are unique across known skill locations; relative Markdown links in
the docs and skills resolve; no absolute user paths are hardcoded.

Usage: python scripts/check_skills.py [repo_root]
Exit code 0 when all checks pass, 1 otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REQUIRED_DOCS = ["README.md", "AGENTS.md", "AGENT-START.md", "docs/skills-guide.md"]
EXPECTED_SKILLS = {
    "sdio-contract-review",
    "sdio-network-preflight",
    "sdio-windows-a",
    "sdio-windows-b",
    "sdio-ubuntu-management",
    "sdio-provider-verification",
    "sdio-integration-validation",
    "sdio-handoff",
}
# Docs that skills link to but that are not in the repository yet. A broken
# link to one of these is reported as PENDING (not a failure) so the gap stays
# visible; remove an entry once the file is added.
PENDING_DOCS = {
    "docs/implementation-specification.md",
    "docs/detailed-software-design.md",
    "docs/implementation-ubuntu-management.md",
}
SKILL_DIRS = [".claude/skills", ".opencode/skills"]
KEBAB = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
ABS_PATH = re.compile(r"(?i)\b[a-z]:[\\/](?:users|home)[\\/]|/home/[a-z0-9_-]+/|/Users/[A-Za-z0-9_-]+/")


def parse_frontmatter(text: str) -> dict[str, str] | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        if ":" in line and not line.startswith((" ", "\t")):
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip().strip("\"'")
    return None  # no closing delimiter


def check_links(path: Path, text: str, root: Path, pending: set[str] | None = None) -> list[str]:
    errors = []
    for target in LINK.findall(text):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
            continue  # URL, mailto, anchor
        local = target.split("#", 1)[0]
        resolved = (path.parent / local).resolve()
        if not resolved.exists():
            try:
                rel_target = resolved.relative_to(root.resolve()).as_posix()
            except ValueError:
                rel_target = None
            if pending is not None and rel_target in PENDING_DOCS:
                pending.add(rel_target)
            else:
                errors.append(f"{path.relative_to(root)}: broken link -> {target}")
        elif root.resolve() not in resolved.parents and resolved != root.resolve():
            errors.append(f"{path.relative_to(root)}: link leaves repository -> {target}")
    return errors


def run(root: Path, pending: set[str] | None = None) -> list[str]:
    errors: list[str] = []
    if pending is None:
        pending = set()
    checked: list[Path] = []

    for doc in REQUIRED_DOCS:
        p = root / doc
        if p.is_file():
            checked.append(p)
        else:
            errors.append(f"missing required doc: {doc}")

    seen: dict[str, Path] = {}
    for base in SKILL_DIRS:
        base_dir = root / base
        if not base_dir.is_dir():
            continue
        for skill_dir in sorted(d for d in base_dir.iterdir() if d.is_dir()):
            skill_file = skill_dir / "SKILL.md"
            rel = skill_file.relative_to(root)
            if not skill_file.is_file():
                errors.append(f"{skill_dir.relative_to(root)}: missing SKILL.md")
                continue
            checked.append(skill_file)
            fm = parse_frontmatter(skill_file.read_text(encoding="utf-8"))
            if fm is None:
                errors.append(f"{rel}: missing or unterminated frontmatter")
                continue
            name = fm.get("name", "")
            if not KEBAB.match(name):
                errors.append(f"{rel}: name {name!r} is not lowercase kebab-case")
            if name != skill_dir.name:
                errors.append(f"{rel}: name {name!r} does not match directory {skill_dir.name!r}")
            if not fm.get("description"):
                errors.append(f"{rel}: empty description")
            if name in seen:
                errors.append(f"{rel}: duplicate skill id {name!r} (also {seen[name].relative_to(root)})")
            seen[name] = skill_file

    missing = EXPECTED_SKILLS - seen.keys()
    if missing:
        errors.append(f"missing skills: {', '.join(sorted(missing))}")

    for p in checked:
        text = p.read_text(encoding="utf-8")
        errors.extend(check_links(p, text, root, pending))
        if ABS_PATH.search(text):
            errors.append(f"{p.relative_to(root)}: hardcoded absolute user path")

    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent
    pending: set[str] = set()
    errors = run(root, pending)
    for doc in sorted(pending):
        print(f"PENDING linked doc not in repository yet: {doc}")
    for e in errors:
        print(f"FAIL {e}")
    if not errors:
        print("OK: docs and skills pass static checks")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
