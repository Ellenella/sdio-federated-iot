"""Validated YAML configuration for a Windows edge domain.

Credential fields contain reference names only. Secret values are resolved by
process composition roots outside this module and are never logged here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Self
from urllib.parse import urlparse

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from .validation import (
    validate_domain,
    validate_host,
    validate_identifier,
    validate_ref_name,
)

Identifier = Annotated[str, AfterValidator(validate_identifier)]
DomainId = Annotated[str, AfterValidator(validate_domain)]
Host = Annotated[str, AfterValidator(validate_host)]
RefName = Annotated[str, AfterValidator(validate_ref_name)]

_CANONICAL_RESOURCE_IDS = {
    "intersection-a": (
        "sensor-a",
        "controller-a",
        "light-a",
        "controller-a-remote-input",
    ),
    "intersection-b": (
        "sensor-b",
        "controller-b",
        "light-b",
        "controller-b-remote-input",
    ),
}


class ConfigModel(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        validate_default=True,
    )


class MqttConfig(ConfigModel):
    local_host: Host
    local_port: int = Field(ge=1, le=65535)
    local_credential_ref: RefName
    peer_advertised_host: Host
    peer_port: int = Field(ge=1, le=65535)
    peer_ca_ref: RefName
    # PROVISIONAL (Windows B handoff, C3): separate role-specific local broker
    # credentials for the agent process and the snapshot requester CLI, so no
    # process shares one privileged account (spec §6, §11.1).
    agent_credential_ref: RefName | None = None
    requester_credential_ref: RefName | None = None


class PeerConfig(ConfigModel):
    """Trusted endpoint of a peer domain's broker, used by the source agent.

    Read from local configuration only; never from a requester or an
    assignment (spec §6).  ``identity`` is this domain's username at the peer
    broker (for example ``peer-b`` at Broker A).
    """

    host: Host
    port: int = Field(ge=1, le=65535)
    identity: Identifier
    credential_ref: RefName
    ca_ref: RefName


class WampConfig(ConfigModel):
    url: str = Field(min_length=1, max_length=2048)
    realm: Identifier
    authid: Identifier
    secret_ref: RefName
    # CA that signs the management WSS certificate; pinned for this connection.
    ca_ref: RefName | None = None

    @field_validator("url")
    @classmethod
    def _validate_wss_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme != "wss":
            raise ValueError("WAMP url must use the wss scheme")
        if not parsed.hostname:
            raise ValueError("WAMP url must include a hostname")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("WAMP url must not embed credentials")
        if parsed.fragment:
            raise ValueError("WAMP url must not include a fragment")
        return value


class SensorConfig(ConfigModel):
    interval_seconds: int = Field(ge=1, le=3600)
    profile: list[int] = Field(min_length=1, max_length=1024)
    max_vehicle_count: int = Field(ge=1, le=100)
    export: bool

    @model_validator(mode="after")
    def _validate_profile(self) -> Self:
        for index, count in enumerate(self.profile):
            if not 0 <= count <= self.max_vehicle_count:
                raise ValueError(
                    "profile entries must be between 0 and max_vehicle_count "
                    f"(index {index})"
                )
        return self


class ControllerConfig(ConfigModel):
    remote_timeout_seconds: int = Field(ge=1, le=60)
    base_green_seconds: int = Field(ge=1, le=3600)
    min_green_seconds: int = Field(ge=1, le=3600)
    max_green_seconds: int = Field(ge=1, le=3600)
    fixed_green_seconds: int | None = Field(default=None, ge=1, le=3600)
    yellow_seconds: int = Field(ge=1, le=3600)
    red_seconds: int = Field(ge=1, le=3600)

    @model_validator(mode="after")
    def _validate_green_bounds(self) -> Self:
        if not self.min_green_seconds <= self.base_green_seconds <= self.max_green_seconds:
            raise ValueError(
                "green durations must satisfy min_green_seconds <= "
                "base_green_seconds <= max_green_seconds"
            )
        if (
            self.fixed_green_seconds is not None
            and not self.min_green_seconds
            <= self.fixed_green_seconds
            <= self.max_green_seconds
        ):
            raise ValueError(
                "fixed_green_seconds must be between min_green_seconds and "
                "max_green_seconds"
            )
        return self

    @property
    def effective_fixed_green_seconds(self) -> int:
        """Fixed fallback duration; defaults to the base green duration."""

        if self.fixed_green_seconds is None:
            return self.base_green_seconds
        return self.fixed_green_seconds


class DomainConfig(ConfigModel):
    domain_id: DomainId
    sensor_id: Identifier
    controller_id: Identifier
    light_id: Identifier
    remote_input_id: Identifier
    remote_slot: Identifier
    mqtt: MqttConfig
    wamp: WampConfig
    sensor: SensorConfig
    controller: ControllerConfig
    # PROVISIONAL (Windows B handoff, C3): peer brokers keyed by domain ID.
    peers: dict[DomainId, PeerConfig] = Field(default_factory=dict, max_length=8)

    @model_validator(mode="after")
    def _validate_identity(self) -> Self:
        if self.wamp.authid != self.domain_id:
            raise ValueError("wamp.authid must equal domain_id")
        if self.domain_id in self.peers:
            raise ValueError("peers must not contain this domain's own ID")
        expected = _CANONICAL_RESOURCE_IDS[self.domain_id]
        actual = (
            self.sensor_id,
            self.controller_id,
            self.light_id,
            self.remote_input_id,
        )
        if actual != expected:
            raise ValueError(
                "sensor_id, controller_id, light_id, and remote_input_id must "
                f"match canonical IDs for {self.domain_id}"
            )
        return self


def load_domain_config(path: str | Path) -> DomainConfig:
    """Load and validate a domain YAML config without resolving secrets."""

    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError("domain configuration root must be a mapping")
    return DomainConfig.model_validate(data)
