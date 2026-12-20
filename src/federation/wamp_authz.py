"""Exact WAMP URI authorization and denied-call behavior.

Gate 1 is Crossbar static permissions (config/crossbar/config.template.json): one
role per agent domain with match=exact URIs, so a domain cannot register or
call another domain's procedures at the router. This module is gate 2,
applied inside the coordinator to the authenticated caller context.

Explicitly denied (each has an isolated test):
- unrelated URIs for every role;
- agent calling anything except the exact coordinator allow-list;
- wrong domain: payload/claimed domain differs from authenticated domain;
- agent registering/calling another domain's agent procedures, including
  controller_sync impersonation;
- agent calling any agent procedure (peer-to-peer RPC via the router);
- reconciler calling anything except sync_intents / flow_status;
- coordinator calling unrelated URIs; unknown roles.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from federation.contracts import (
    AGENT_PROC_KINDS,
    COORDINATOR_CALLABLE_BY_AGENT,
    COORDINATOR_CALLABLE_BY_OPERATOR,
    COORDINATOR_CALLABLE_BY_RECONCILER,
    COORDINATOR_REGISTERED,
    PROC_AGENT_PREFIX,
    ROLE_AGENT,
    ROLE_COORDINATOR,
    ROLE_OPERATOR,
    ROLE_RECONCILER,
    SessionInfo,
    is_valid_ident,
)
from federation.errors import AuthorizationError


@dataclass(frozen=True)
class AuthzDecision:
    allow: bool
    reason: str = ""


def parse_agent_uri(uri: str) -> Optional[tuple[str, str]]:
    """Return (domain_id, kind) for exact agent procedure URIs, else None."""
    if not uri.startswith(PROC_AGENT_PREFIX):
        return None
    parts = uri[len(PROC_AGENT_PREFIX):].split(".")
    if len(parts) != 2:
        return None
    domain, kind = parts
    if not is_valid_ident(domain) or kind not in AGENT_PROC_KINDS:
        return None
    return domain, kind


# Backwards-compatible name.
parse_agent_domain_from_uri = parse_agent_uri


class WampAuthorizer:
    def authorize_call(self, caller: SessionInfo, procedure: str, *,
                       claimed_domain: Optional[str] = None) -> AuthzDecision:
        role = caller.authrole
        if role == ROLE_AGENT:
            if procedure in COORDINATOR_CALLABLE_BY_AGENT:
                if claimed_domain is not None and claimed_domain != caller.domain_id:
                    return AuthzDecision(False, "wrong domain: authenticated domain does not match claim")
                return AuthzDecision(True, "agent->coordinator exact allow")
            if parse_agent_uri(procedure) is not None:
                return AuthzDecision(False, "agents must not call agent procedures")
            return AuthzDecision(False, f"unrelated URI denied for agent: {procedure}")

        if role == ROLE_COORDINATOR:
            if parse_agent_uri(procedure) is not None:
                return AuthzDecision(True, "coordinator->agent exact procedure")
            return AuthzDecision(False, f"coordinator may not call unrelated URI: {procedure}")

        if role == ROLE_RECONCILER:
            if procedure in COORDINATOR_CALLABLE_BY_RECONCILER:
                return AuthzDecision(True, "reconciler->coordinator intent sync/status")
            return AuthzDecision(False, f"reconciler may not call {procedure}")

        if role == ROLE_OPERATOR:
            if procedure in COORDINATOR_CALLABLE_BY_OPERATOR:
                return AuthzDecision(True, "operator->coordinator board mapping administration")
            return AuthzDecision(False, f"operator may not call {procedure}")

        return AuthzDecision(False, f"unknown role denied: {role}")

    def authorize_register(self, registrant: SessionInfo, procedure: str) -> AuthzDecision:
        role = registrant.authrole
        if role == ROLE_COORDINATOR:
            if procedure in COORDINATOR_REGISTERED:
                return AuthzDecision(True, "coordinator registers management RPCs")
            return AuthzDecision(False, "coordinator cannot register unrelated URI")
        if role == ROLE_AGENT:
            parsed = parse_agent_uri(procedure)
            if parsed is None:
                return AuthzDecision(False, "agent cannot register unrelated URI")
            domain, kind = parsed
            if domain != registrant.domain_id:
                return AuthzDecision(False, f"wrong domain: cannot register another domain's {kind}")
            return AuthzDecision(True, f"agent registers own {kind}")
        if role in (ROLE_RECONCILER, ROLE_OPERATOR):
            return AuthzDecision(False, f"{role} registers no WAMP procedures")
        return AuthzDecision(False, f"unknown role denied: {role}")

    def require_call(self, caller: SessionInfo, procedure: str, **kwargs) -> None:
        d = self.authorize_call(caller, procedure, **kwargs)
        if not d.allow:
            raise AuthorizationError(d.reason)

    def require_register(self, registrant: SessionInfo, procedure: str) -> None:
        d = self.authorize_register(registrant, procedure)
        if not d.allow:
            raise AuthorizationError(d.reason)


def deny_controller_sync_impersonation(caller: SessionInfo, target_domain: str) -> None:
    """Only the coordinator may invoke a domain's controller_sync, and only
    that domain's own agent may register it."""
    if caller.authrole == ROLE_COORDINATOR:
        return
    raise AuthorizationError(
        f"controller_sync impersonation denied: caller={caller.domain_id} role={caller.authrole} "
        f"target={target_domain}"
    )
