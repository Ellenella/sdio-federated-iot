#!/usr/bin/env python3
"""Static validation of the project Crossbar config against contracts.py.

Read-only. This is NOT a substitute for `crossbar check` against the
installed Crossbar version (not installed at Gate 0).

    python3 scripts/validate_crossbar_config.py config/crossbar/config.template.json [--rendered]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from federation import contracts as c  # noqa: E402

DOMAINS = ("intersection-a", "intersection-b")
WILDCARD_BINDS = {"0.0.0.0", "::", "", "*"}


def expected_roles() -> dict[str, dict[str, set[str]]]:
    roles: dict[str, dict[str, set[str]]] = {}
    for d in DOMAINS:
        roles[c.router_agent_role(d)] = {
            "call": set(c.COORDINATOR_CALLABLE_BY_AGENT),
            "register": {c.agent_proc_uri(d, k) for k in c.AGENT_PROC_KINDS},
        }
    roles[c.ROLE_COORDINATOR] = {
        "call": {c.agent_proc_uri(d, k) for d in DOMAINS for k in c.AGENT_PROC_KINDS},
        "register": set(c.COORDINATOR_REGISTERED),
    }
    roles[c.ROLE_RECONCILER] = {"call": set(c.COORDINATOR_CALLABLE_BY_RECONCILER), "register": set()}
    roles[c.ROLE_OPERATOR] = {"call": set(c.COORDINATOR_CALLABLE_BY_OPERATOR), "register": set()}
    return roles


def _walk(obj: Any):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _strip_comments(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_comments(v) for k, v in obj.items() if not k.startswith("_comment")}
    if isinstance(obj, list):
        return [_strip_comments(v) for v in obj]
    return obj


def validate(cfg: dict[str, Any], *, rendered: bool = False) -> list[str]:
    problems: list[str] = []
    text = json.dumps(_strip_comments(cfg))
    if re.search(r"anonymous", text, re.I):
        problems.append("anonymous role/auth present")
    workers = [w for w in cfg.get("workers", []) if w.get("type") == "router"]
    if len(workers) != 1:
        return problems + ["expected exactly one router worker"]
    w = workers[0]
    realms = w.get("realms", [])
    if [r.get("name") for r in realms] != [c.REALM_NAME]:
        problems.append(f"expected exactly one realm '{c.REALM_NAME}'")
        return problems
    exp = expected_roles()
    got_roles = {r["name"]: r for r in realms[0].get("roles", [])}
    if set(got_roles) != set(exp):
        problems.append(f"roles {sorted(got_roles)} != expected {sorted(exp)}")
    for name, role in got_roles.items():
        if "authorizer" in role:
            problems.append(f"role {name}: dynamic authorizer not expected")
        calls, regs = set(), set()
        for p in role.get("permissions", []):
            uri = p.get("uri", "")
            if p.get("match") != "exact":
                problems.append(f"role {name}: {uri} match={p.get('match')} (must be exact)")
            allow = p.get("allow", {})
            if allow.get("publish") or allow.get("subscribe"):
                problems.append(f"role {name}: {uri} allows pub/sub")
            if allow.get("call"):
                calls.add(uri)
                if not p.get("disclose", {}).get("caller"):
                    problems.append(f"role {name}: {uri} call without disclose.caller")
            if allow.get("register"):
                regs.add(uri)
        if name in exp:
            if calls != exp[name]["call"]:
                problems.append(f"role {name}: call set mismatch extra={sorted(calls - exp[name]['call'])} "
                                f"missing={sorted(exp[name]['call'] - calls)}")
            if regs != exp[name]["register"]:
                problems.append(f"role {name}: register set mismatch extra={sorted(regs - exp[name]['register'])} "
                                f"missing={sorted(exp[name]['register'] - regs)}")

    agent_roles = {c.router_agent_role(d) for d in DOMAINS}
    service_roles = {c.ROLE_COORDINATOR, c.ROLE_RECONCILER, c.ROLE_OPERATOR}
    for t in w.get("transports", []):
        ep = t.get("endpoint", {})
        auths = [v for k, v in _walk(t) if k == "auth"]
        if not auths:
            problems.append(f"transport {ep.get('type')}: no auth")
        for auth in auths:
            if set(auth) != {"ticket"}:
                problems.append(f"transport {ep.get('type')}: auth methods {sorted(auth)} (ticket only)")
        principals = {pid: p for a in auths for pid, p in a.get("ticket", {}).get("principals", {}).items()}
        for pid, p in principals.items():
            if not str(p.get("ticket", "")).startswith("${"):
                problems.append(f"principal {pid}: literal ticket in config (use env reference)")
        if ep.get("type") == "tcp":
            if ep.get("interface") in WILDCARD_BINDS or "interface" not in ep:
                problems.append("tcp transport binds all interfaces")
            tls = ep.get("tls") or {}
            if not tls.get("key") or not tls.get("certificate"):
                problems.append("tcp transport without TLS")
            if ep.get("port") in (6443, 10250, 1883, 22):
                problems.append(f"tcp transport uses reserved port {ep.get('port')}")
            if {p.get("role") for p in principals.values()} - agent_roles:
                problems.append("LAN transport admits non-agent principals")
            for pid, p in principals.items():
                if p.get("role") != c.router_agent_role(pid):
                    problems.append(f"principal {pid} mapped to role {p.get('role')}")
            paths = t.get("paths", {})
            if set(paths) - {"ws"}:
                problems.append(f"LAN web transport exposes extra paths {sorted(set(paths) - {'ws'})}")
        elif ep.get("type") == "unix":
            if {p.get("role") for p in principals.values()} - service_roles:
                problems.append("service socket admits agent principals")
        else:
            problems.append(f"unexpected endpoint type {ep.get('type')}")
    if rendered and "@@" in text:
        problems.append("unrendered @@PLACEHOLDER@@ remains")
    return problems


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cfg = json.loads(Path(argv[0]).read_text())
    problems = validate(cfg, rendered="--rendered" in argv)
    for p in problems:
        print(f"FAIL: {p}")
    print("OK (static only; run `crossbar check` on the installed version)" if not problems else
          f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
