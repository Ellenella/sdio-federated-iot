"""Provisional Ubuntu management contracts.

WIRE CONTRACT STATUS: provisional-ubuntu-v1
These URI/field names are NOT approved shared wire contracts. Windows A
(common models) and Windows B (agent/WAMP client) must review them with
sdio-contract-review before LAN integration. UML/internal names may differ
from wire names.

v1 changes vs v0 (proposals for review, see docs/ubuntu/handoff.md):
- per-domain Crossbar roles (agent-<domain>) instead of one shared "agent";
- every served assignment carries ``offer_seq``; install ACKs echo it;
- poll replies carry explicit ``removals`` (retiring routes) in addition to
  ``assignments``; agents ACK removals with kind="removal";
- reconciler -> coordinator procedures ``sync_intents`` / ``flow_status``.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional

CONTRACT_VERSION = "provisional-ubuntu-v1"
REALM_NAME = "sdio"

# Identifier rule for domain ids, resource ids and destination targets:
# lowercase DNS-label style. No dots (WAMP URI segments), no '/', '+', '#'
# (MQTT topic segments), bounded length.
IDENT_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def is_valid_ident(value: object) -> bool:
    return isinstance(value, str) and IDENT_RE.fullmatch(value) is not None


def require_ident(value: object, what: str) -> str:
    if not is_valid_ident(value):
        raise ValueError(f"invalid {what}: must match {IDENT_RE.pattern}")
    return str(value)


# --- roles ---------------------------------------------------------------
# Logical roles used inside the coordinator. On the router every agent has
# its own role ``agent-<domain>`` so URIs can be bound per domain with
# match=exact (Crossbar static permissions cannot template on authid).
ROLE_AGENT = "agent"
ROLE_COORDINATOR = "coordinator"
ROLE_RECONCILER = "reconciler"
# Operator: board-mapping administration. Admitted ONLY on the local Unix
# service socket (never the LAN listener); see config.template.json.
ROLE_OPERATOR = "operator"
PRODUCTION_ROLES = frozenset({ROLE_AGENT, ROLE_COORDINATOR, ROLE_RECONCILER, ROLE_OPERATOR})
ROUTER_AGENT_ROLE_PREFIX = "agent-"


def router_agent_role(domain_id: str) -> str:
    return ROUTER_AGENT_ROLE_PREFIX + require_ident(domain_id, "domain_id")


# --- procedures ----------------------------------------------------------
# Agent -> coordinator (exact).
PROC_REGISTER = "sdio.coordinator.v1.register"
PROC_POLL_ASSIGNMENTS = "sdio.coordinator.v1.poll_assignments"
PROC_ACK_ROUTE = "sdio.coordinator.v1.ack_route"
PROC_DISCOVER = "sdio.coordinator.v1.discover"
PROC_REQUEST_SNAPSHOT = "sdio.coordinator.v1.request_snapshot"

COORDINATOR_CALLABLE_BY_AGENT = frozenset(
    {
        PROC_REGISTER,
        PROC_POLL_ASSIGNMENTS,
        PROC_ACK_ROUTE,
        PROC_DISCOVER,
        PROC_REQUEST_SNAPSHOT,
    }
)

# Reconciler -> coordinator (exact). The reconciler never touches SQLite.
PROC_SYNC_INTENTS = "sdio.coordinator.v1.sync_intents"
PROC_FLOW_STATUS = "sdio.coordinator.v1.flow_status"
COORDINATOR_CALLABLE_BY_RECONCILER = frozenset({PROC_SYNC_INTENTS, PROC_FLOW_STATUS})

# Operator -> coordinator (exact). Board mappings are operator-owned: never
# derived from agent inventory, IOFlows or provider listings.
PROC_OP_SET_BOARD_MAPPING = "sdio.operator.v1.set_board_mapping"
PROC_OP_REMOVE_BOARD_MAPPING = "sdio.operator.v1.remove_board_mapping"
PROC_OP_LIST_BOARD_MAPPINGS = "sdio.operator.v1.list_board_mappings"
PROC_OP_BOARD_STATUS = "sdio.operator.v1.board_status"
COORDINATOR_CALLABLE_BY_OPERATOR = frozenset(
    {PROC_OP_SET_BOARD_MAPPING, PROC_OP_REMOVE_BOARD_MAPPING, PROC_OP_LIST_BOARD_MAPPINGS, PROC_OP_BOARD_STATUS}
)

COORDINATOR_REGISTERED = (
    COORDINATOR_CALLABLE_BY_AGENT | COORDINATOR_CALLABLE_BY_RECONCILER | COORDINATOR_CALLABLE_BY_OPERATOR
)

# Agent-registered, coordinator-callable (exact per domain).
PROC_AGENT_PREFIX = "sdio.agent.v1."
AGENT_PROC_KINDS = ("read_local", "controller_sync")
# Backwards-compatible aliases used by earlier code.
PROC_AGENT_READ_LOCAL_PREFIX = PROC_AGENT_PREFIX
PROC_AGENT_READ_LOCAL_SUFFIX = ".read_local"
PROC_AGENT_CONTROLLER_SYNC_SUFFIX = ".controller_sync"


def agent_proc_uri(domain_id: str, kind: str) -> str:
    if kind not in AGENT_PROC_KINDS:
        raise ValueError(f"unknown agent procedure kind: {kind}")
    return f"{PROC_AGENT_PREFIX}{require_ident(domain_id, 'domain_id')}.{kind}"


def agent_read_local_uri(domain_id: str) -> str:
    return agent_proc_uri(domain_id, "read_local")


def agent_controller_sync_uri(domain_id: str) -> str:
    return agent_proc_uri(domain_id, "controller_sync")


# --- enums ---------------------------------------------------------------
class RouteRole(str, Enum):
    SOURCE = "source"
    DESTINATION = "destination"


class AckKind(str, Enum):
    INSTALL = "install"
    REMOVAL = "removal"


class PollOutcomeKind(str, Enum):
    """Authoritative poll semantics: timeout/error is NOT empty."""

    OK = "ok"
    TIMEOUT = "timeout"
    ERROR = "error"
    NOT_REGISTERED = "not_registered"


class RunProfile(str, Enum):
    ISOLATED = "isolated"
    INTEGRATED = "integrated"


# --- value objects -------------------------------------------------------
@dataclass(frozen=True)
class ResourceKey:
    domain_id: str
    resource_id: str

    def as_tuple(self) -> tuple[str, str]:
        return self.domain_id, self.resource_id


@dataclass(frozen=True)
class InventoryResource:
    domain_id: str
    resource_id: str
    kind: str
    exportable: bool = False  # default-deny: export must be explicit
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionInfo:
    """Caller identity derived ONLY from authenticated router context."""

    domain_id: str
    session_id: str
    authid: str
    authrole: str


@dataclass(frozen=True)
class RouteAssignment:
    """Coordinator-owned grant served to one agent session.

    flow_generation (K8s) != route_revision != session_id.
    lease_seconds is relative to the AGENT's own poll-start (monotonic,
    host-local). Agents must compute deadline = poll_start + lease_seconds.
    """

    flow_uid: str
    flow_generation: int
    route_revision: int
    role: RouteRole
    domain_id: str
    source_domain: str
    source_resource: str
    destination_domain: str
    destination_target: str
    schema: str
    lease_seconds: int
    session_id: str
    offer_seq: int = 0
    # Admitted board tuple when integrated; never credentials. Management
    # evidence only - not part of MQTT observation payloads.
    admitted_provider_scope: Optional[str] = None
    admitted_managed_uid: Optional[str] = None
    admitted_external_board_id: Optional[str] = None

    def to_wire(self) -> dict[str, Any]:
        d = asdict(self)
        d["role"] = self.role.value
        return d


@dataclass(frozen=True)
class RouteRemoval:
    """Instruction to uninstall a route revision; agent ACKs kind=removal."""

    flow_uid: str
    route_revision: int
    role: RouteRole
    domain_id: str
    destination_target: str
    source_resource: str
    reason: str = ""

    def to_wire(self) -> dict[str, Any]:
        d = asdict(self)
        d["role"] = self.role.value
        return d


@dataclass(frozen=True)
class RouteAck:
    flow_uid: str
    route_revision: int
    role: RouteRole
    kind: AckKind
    domain_id: str
    session_id: str
    offer_seq: Optional[int] = None


@dataclass(frozen=True)
class PollResult:
    """Authoritative poll result. Callers must branch on outcome."""

    outcome: PollOutcomeKind
    assignments: tuple[RouteAssignment, ...] = ()
    removals: tuple[RouteRemoval, ...] = ()
    poll_started_mono: float = 0.0
    detail: str = ""

    @property
    def is_authoritative(self) -> bool:
        return self.outcome is PollOutcomeKind.OK

    def to_wire(self) -> dict[str, Any]:
        return {
            "contract": CONTRACT_VERSION,
            "outcome": self.outcome.value,
            "assignments": [a.to_wire() for a in self.assignments],
            "removals": [r.to_wire() for r in self.removals],
            "detail": self.detail,
        }


@dataclass(frozen=True)
class BoardMapping:
    """Operator-owned mapping; never from inbound inventory/IOFlow."""

    resource_key: ResourceKey
    provider_scope: str
    managed_uid: str
    external_board_id: str

    def identity_tuple(self) -> tuple[str, str, str]:
        return (self.provider_scope, self.managed_uid, self.external_board_id)


@dataclass(frozen=True)
class AdmittedBoardIdentity:
    provider_scope: str
    managed_uid: str
    external_board_id: str
    authenticated_board_id: str
    evidence_mono: float
    expires_mono: float
    epoch: int = 0

    def remaining_whole_seconds(self, now_mono: float) -> int:
        rem = int(self.expires_mono - now_mono)
        return rem if rem > 0 else 0

    def to_admitted_json(self) -> dict[str, Any]:
        return {
            "provider_scope": self.provider_scope,
            "managed_uid": self.managed_uid,
            "external_board_id": self.external_board_id,
            "authenticated_board_id": self.authenticated_board_id,
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class SnapshotRequest:
    requester_domain: str
    requester_session: str
    source_domain: str
    source_resource: str
    correlation_id: str
    timeout_seconds: float = 2.0


@dataclass(frozen=True)
class SnapshotResult:
    correlation_id: str
    observation: Mapping[str, Any]
    source_domain: str
    source_resource: str


# --- proposed lab timing defaults (management plane only) ----------------
# provider_scope of every Stack4Things/Crossplane board mapping.
S4T_PROVIDER_SCOPE = "s4t"
BOARD_REFRESH_INTERVAL_S = 2.0
BOARD_EVIDENCE_TTL_S = 6.0
DEFAULT_ENDPOINT_LEASE_S = 10
MAX_ENDPOINT_LEASE_S = 10
# Upper bound on agent poll request latency (agent poll-start -> coordinator
# receipt). Used to derive a conservative LOWER bound on an endpoint's lease
# deadline from coordinator-local serve time.
MAX_POLL_LATENCY_S = 1.0
# Margin added to coordinator-side cleanup UPPER bounds (clock rate drift,
# scheduling). Upper bounds are for cleanup only, never proof of validity.
UPPER_BOUND_MARGIN_S = 1.0
# Domain is considered live if it polled/registered within this window.
DOMAIN_LIVENESS_S = 15.0
# Intent authority lapses if the reconciler has not completed a successful
# full sync within this window; renewals then stop.
INTENT_AUTHORITY_TTL_S = 30.0
SNAPSHOT_MAX_TIMEOUT_S = 5.0
