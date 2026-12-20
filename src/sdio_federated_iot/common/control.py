"""Strict WAMP control-plane and local snapshot payloads (spec §8.1–8.2).

These models cover the dict arguments and results of the agent-facing
procedures (register, poll, ack, discover, snapshot, read_local) and the local
MQTT snapshot request/response.  Data-plane payloads (``Observation``,
``RouteEnvelope``) and ``Assignment``/``Ack`` stay in ``common.models``.

Status: the shapes follow implementation specification v1.0.  Items marked
PROVISIONAL are not fixed by the specification and still need agreement with
Windows B and Ubuntu (see docs/contract-review-2026-12-17.md).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from .errors import ErrorCode
from .models import (
    Assignment,
    ContractModel,
    DomainId,
    FlowUid,
    Identifier,
    Observation,
    ObservationSchema,
)
Capability = Literal["vehicle-count"]

MAX_INVENTORY_RESOURCES = 16
MAX_HEALTH_ENTRIES = 16
MAX_ASSIGNMENTS = 16
MAX_DISCOVERED_RESOURCES = 16
MAX_AGE_MS = 24 * 60 * 60 * 1000


def _unique(values: list[str], field: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{field} must not contain duplicates")


# --- registration (sdio.domain.{d}.register) ------------------------------


class ResourceKind(StrEnum):
    SENSOR = "sensor"
    CONTROLLER_INPUT = "controller-input"


class InventoryResource(ContractModel):
    id: Identifier
    kind: ResourceKind
    capability: Capability
    schema_: ObservationSchema = Field(alias="schema")
    export: bool
    slot: Identifier | None = None

    @model_validator(mode="after")
    def _validate_kind(self) -> Self:
        if self.kind is ResourceKind.CONTROLLER_INPUT:
            if self.slot is None:
                raise ValueError("controller-input resources require a slot")
            if self.export:
                raise ValueError("controller-input resources cannot be exported")
        elif self.slot is not None:
            raise ValueError("only controller-input resources carry a slot")
        return self


class RegistrationRequest(ContractModel):
    agent_instance: UUID
    resources: list[InventoryResource] = Field(
        min_length=1, max_length=MAX_INVENTORY_RESOURCES
    )

    @model_validator(mode="after")
    def _validate_unique(self) -> Self:
        _unique([r.id for r in self.resources], "resources ids")
        return self


class RegistrationResponse(ContractModel):
    session_id: UUID
    poll_interval_seconds: int = Field(ge=1, le=10)


# --- poll (sdio.domain.{d}.poll) ------------------------------------------


class SensorHealth(ContractModel):
    resource_id: Identifier
    fresh: bool
    last_sample_age_ms: int | None = Field(ge=0, le=MAX_AGE_MS)
    export: bool


class SourceRouteHealth(ContractModel):
    uid: FlowUid
    revision: int = Field(ge=1)
    role: Literal["source"]
    connected: bool
    forwarded_count: int = Field(ge=0)


class DestinationRouteHealth(ContractModel):
    """Destination report: ``accepted_count`` and age instead of forwarded count.

    PROVISIONAL: spec §8.2 does not say whether a destination also reports
    ``connected``; it is omitted here because the destination's liveness is
    its local broker subscription, which the agent reports via ACK.
    """

    uid: FlowUid
    revision: int = Field(ge=1)
    role: Literal["destination"]
    accepted_count: int = Field(ge=0)
    last_valid_sample_age_ms: int | None = Field(ge=0, le=MAX_AGE_MS)


RouteHealth = Annotated[
    SourceRouteHealth | DestinationRouteHealth, Field(discriminator="role")
]


class PollRequest(ContractModel):
    session_id: UUID
    sensor_health: list[SensorHealth] = Field(max_length=MAX_HEALTH_ENTRIES)
    route_health: list[RouteHealth] = Field(max_length=MAX_HEALTH_ENTRIES)

    @model_validator(mode="after")
    def _validate_unique(self) -> Self:
        _unique([h.resource_id for h in self.sensor_health], "sensor_health ids")
        _unique(
            [f"{h.uid}/{h.role}" for h in self.route_health],
            "route_health uid/role pairs",
        )
        return self


class PollResponse(ContractModel):
    """Full authoritative assignment set for the polling session.

    Routes absent from a *successful* response are removed by the agent; a
    timeout or error is never treated as an empty set.
    """

    session_id: UUID
    assignments: list[Assignment] = Field(max_length=MAX_ASSIGNMENTS)

    @model_validator(mode="after")
    def _validate_unique(self) -> Self:
        _unique(
            [f"{a.uid}/{a.role.value}" for a in self.assignments],
            "assignments uid/role pairs",
        )
        return self


# --- discovery (sdio.domain.{d}.discover) ---------------------------------


class DiscoveryRequest(ContractModel):
    session_id: UUID
    source_domain: DomainId
    capability: Capability
    schema_: ObservationSchema = Field(alias="schema")


class DiscoveredResource(ContractModel):
    domain_id: DomainId
    resource_id: Identifier
    capability: Capability
    schema_: ObservationSchema = Field(alias="schema")
    available: bool


class DiscoveryResponse(ContractModel):
    resources: list[DiscoveredResource] = Field(max_length=MAX_DISCOVERED_RESOURCES)


# --- snapshot (WAMP sdio.domain.{d}.snapshot, sdio.agent.{d}.read_local) --


class SnapshotRequest(ContractModel):
    """Agent -> coordinator one-shot snapshot request."""

    session_id: UUID
    source_domain: DomainId
    resource_id: Identifier
    request_id: UUID


class ReadLocalRequest(ContractModel):
    """Coordinator -> source agent ``read_local`` argument.

    Spec §8.1: "calls source read_local with resource ID and request ID".
    The key is ``request_id`` (Ubuntu's provisional ``correlation_id`` is not
    in the specification).
    """

    resource_id: Identifier
    request_id: UUID


class ErrorBody(ContractModel):
    """PROVISIONAL project error body for snapshot responses.

    ``message`` is sanitized: no secrets, hosts or denied resource details.
    """

    code: ErrorCode
    message: str | None = Field(default=None, max_length=256)


class SnapshotResponse(ContractModel):
    """Exactly one of ``observation`` or ``error``, correlated by request ID.

    Used for the WAMP snapshot/read_local result and the local MQTT response
    on ``domains/{domain}/responses/snapshot/{request_id}``.
    """

    request_id: UUID
    observation: Observation | None = None
    error: ErrorBody | None = None

    @model_validator(mode="after")
    def _validate_one_of(self) -> Self:
        if (self.observation is None) == (self.error is None):
            raise ValueError("exactly one of observation or error is required")
        return self

    def model_dump(self, **kwargs):  # type: ignore[override]
        kwargs.setdefault("exclude_none", True)
        return super().model_dump(**kwargs)

    def model_dump_json(self, **kwargs):  # type: ignore[override]
        kwargs.setdefault("exclude_none", True)
        return super().model_dump_json(**kwargs)


class LocalSnapshotRequest(ContractModel):
    """Requester CLI -> local agent on ``domains/{domain}/requests/snapshot``."""

    request_id: UUID
    source_domain: DomainId
    capability: Capability
    schema_: ObservationSchema = Field(alias="schema")
