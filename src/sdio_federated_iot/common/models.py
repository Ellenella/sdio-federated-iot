"""Strict shared wire models for the SDI/O federation prototype."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .topics import local_observation, peer_ingress
from .validation import (
    CAPABILITY_VEHICLE_COUNT,
    OBSERVATION_SCHEMA,
    validate_domain,
    validate_flow_uid,
    validate_host,
    validate_identifier,
)

Identifier = Annotated[str, AfterValidator(validate_identifier)]
DomainId = Annotated[str, AfterValidator(validate_domain)]
FlowUid = Annotated[str, AfterValidator(validate_flow_uid)]
Host = Annotated[str, AfterValidator(validate_host)]
ObservationSchema = Literal["traffic.observation.v1"]

CAPABILITIES = frozenset({CAPABILITY_VEHICLE_COUNT})
SCHEMAS = frozenset({OBSERVATION_SCHEMA})


class Density(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class Role(StrEnum):
    SOURCE = "source"
    DESTINATION = "destination"


class Operation(StrEnum):
    INSTALL = "install"
    REMOVE = "remove"


class AckResult(StrEnum):
    OK = "ok"
    INVALID = "invalid"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    STALE_SESSION = "stale_session"
    STALE_REVISION = "stale_revision"
    SLOT_CONFLICT = "slot_conflict"
    TIMEOUT = "timeout"


def density_for_count(count: object) -> Density:
    """Derive validated density from an integer vehicle count."""

    if isinstance(count, bool) or not isinstance(count, int):
        raise ValueError("vehicle_count must be an integer")
    if not 0 <= count <= 100:
        raise ValueError("vehicle_count must be between 0 and 100")
    if count <= 9:
        return Density.LOW
    if count <= 19:
        return Density.MEDIUM
    return Density.HIGH


class ContractModel(BaseModel):
    """Immutable strict wire model: no coercion, extras, or reassignment.

    ``serialize_by_alias`` makes nested models (e.g. the ``Observation`` inside
    a ``RouteEnvelope``) emit wire keys such as ``schema``, not ``schema_``.
    """

    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        validate_default=True,
        serialize_by_alias=True,
    )


class Observation(ContractModel):
    schema_: ObservationSchema = Field(alias="schema")
    resource_id: Identifier
    domain_id: DomainId
    boot_id: UUID
    sequence: int = Field(ge=0)
    observed_at: datetime
    vehicle_count: int = Field(ge=0, le=100)
    traffic_density: Density

    @field_validator("observed_at")
    @classmethod
    def _validate_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware UTC")
        if value.utcoffset() != timedelta(0):
            raise ValueError("observed_at must use UTC")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def _validate_density(self) -> Self:
        expected = density_for_count(self.vehicle_count)
        if self.traffic_density is not expected:
            raise ValueError(
                "traffic_density must match vehicle_count: "
                f"expected {expected.value}, got {self.traffic_density.value}"
            )
        return self

    def model_dump(self, **kwargs):  # type: ignore[override]
        kwargs.setdefault("by_alias", True)
        return super().model_dump(**kwargs)

    def model_dump_json(self, **kwargs):  # type: ignore[override]
        kwargs.setdefault("by_alias", True)
        return super().model_dump_json(**kwargs)


class Endpoint(ContractModel):
    host: Host
    port: int = Field(ge=1, le=65535)


class Assignment(ContractModel):
    uid: FlowUid
    generation: int = Field(ge=0)
    revision: int = Field(ge=1)
    role: Role
    source_domain: DomainId
    source_resource: Identifier
    target_domain: DomainId
    target_slot: Identifier
    schema_: ObservationSchema = Field(alias="schema")
    source_topic: str = Field(min_length=1)
    peer_endpoint: Endpoint
    ingress_topic: str = Field(min_length=1)
    max_age_seconds: int = Field(ge=1, le=5)
    lease_seconds: int = Field(ge=1, le=10)

    @model_validator(mode="after")
    def _validate_route(self) -> Self:
        if self.source_domain == self.target_domain:
            raise ValueError("source_domain and target_domain must be distinct")
        expected_source = local_observation(self.source_domain, self.source_resource)
        if self.source_topic != expected_source:
            raise ValueError(
                f"source_topic must equal canonical topic {expected_source!r}"
            )
        expected_ingress = peer_ingress(
            self.target_domain,
            self.source_domain,
            self.uid,
            self.revision,
        )
        if self.ingress_topic != expected_ingress:
            raise ValueError(
                f"ingress_topic must equal canonical topic {expected_ingress!r}"
            )
        return self

    def model_dump(self, **kwargs):  # type: ignore[override]
        kwargs.setdefault("by_alias", True)
        return super().model_dump(**kwargs)

    def model_dump_json(self, **kwargs):  # type: ignore[override]
        kwargs.setdefault("by_alias", True)
        return super().model_dump_json(**kwargs)


class RouteEnvelope(ContractModel):
    flow_uid: FlowUid
    assignment_revision: int = Field(ge=1)
    target_domain: DomainId
    target_slot: Identifier
    observation: Observation

    @model_validator(mode="after")
    def _validate_target(self) -> Self:
        if self.observation.domain_id == self.target_domain:
            raise ValueError(
                "target_domain must differ from the source observation domain"
            )
        return self


class Ack(ContractModel):
    session_id: UUID
    uid: FlowUid
    revision: int = Field(ge=1)
    role: Role
    operation: Operation
    result: AckResult
    reason: str | None = Field(default=None, max_length=256)


# --- Local application payloads (A-owned; not in spec §7 beyond the topics) --


class LightCommand(ContractModel):
    """Controller -> its own light on ``domains/{d}/actuators/{light}/commands``.

    Only a requested duration for the *next* GREEN phase (spec §7.4): the
    light never accepts an immediate or forced phase change.  ``mode`` is
    informational for logs.
    """

    light_id: Identifier
    next_green_seconds: int = Field(ge=1, le=3600)
    mode: Literal["LOCAL_ONLY", "LOCAL_PLUS_REMOTE"]


class LightState(ContractModel):
    """Light -> controller/observers on ``domains/{d}/actuators/{light}/state``."""

    light_id: Identifier
    phase: Literal["GREEN", "YELLOW", "RED"]
    green_seconds: int = Field(ge=1, le=3600)


class InputStatus(ContractModel):
    """Destination mapper -> controller on ``.../inputs/{slot}/status`` (spec §7.4)."""

    flow_uid: FlowUid
    assignment_revision: int = Field(ge=1)
    active: Literal[False]
    reason: Literal["Revoked", "Expired", "SessionChanged"]


MAX_WIRE_BYTES = 8 * 1024


def _reject_constant(value: str) -> object:
    raise ValueError(f"invalid JSON constant: {value}")


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def parse_wire[M: BaseModel](model: type[M], raw: bytes | bytearray) -> M:
    """Strictly decode one MQTT payload into ``model``.

    Rejects payloads over 8 KiB, invalid UTF-8, duplicate keys and
    NaN/Infinity before model validation.  Raises ``ValueError`` (including
    pydantic ``ValidationError``) on any failure.
    """

    data = bytes(raw)
    if len(data) > MAX_WIRE_BYTES:
        raise ValueError("payload exceeds the 8 KiB prototype limit")
    text = data.decode("utf-8")
    try:
        json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except RecursionError as exc:
        raise ValueError("payload nesting too deep") from exc
    return model.model_validate_json(text)
