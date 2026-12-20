"""Contract tests for strict shared wire models."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from sdio_federated_iot.common.models import (
    Ack,
    AckResult,
    Assignment,
    Density,
    Endpoint,
    Observation,
    Operation,
    Role,
    RouteEnvelope,
    density_for_count,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"


def load_json(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def validate_json(model_type, data: dict):
    return model_type.model_validate_json(json.dumps(data))


def test_contract_fixtures_validate() -> None:
    observation = Observation.model_validate_json(
        (FIXTURE_DIR / "observation.valid.json").read_text(encoding="utf-8")
    )
    envelope = RouteEnvelope.model_validate_json(
        (FIXTURE_DIR / "route_envelope.valid.json").read_text(encoding="utf-8")
    )
    assignment = Assignment.model_validate_json(
        (FIXTURE_DIR / "assignment.destination.valid.json").read_text(encoding="utf-8")
    )
    ack = Ack.model_validate_json(
        (FIXTURE_DIR / "ack.valid.json").read_text(encoding="utf-8")
    )

    assert observation.vehicle_count == 25
    assert observation.traffic_density is Density.HIGH
    assert envelope.observation == observation
    assert assignment.role is Role.DESTINATION
    assert assignment.schema_ == "traffic.observation.v1"
    assert ack.result is AckResult.OK
    assert ack.reason is None


def test_observation_json_roundtrip_uses_wire_keys() -> None:
    observation = Observation.model_validate_json(
        (FIXTURE_DIR / "observation.valid.json").read_text(encoding="utf-8")
    )
    encoded = observation.model_dump_json()
    decoded = json.loads(encoded)

    assert decoded["schema"] == "traffic.observation.v1"
    assert "schema_" not in decoded
    assert decoded == load_json("observation.valid.json")
    assert Observation.model_validate_json(encoded) == observation
    assert observation.model_dump(by_alias=True)["schema"] == "traffic.observation.v1"


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, Density.LOW),
        (9, Density.LOW),
        (10, Density.MEDIUM),
        (19, Density.MEDIUM),
        (20, Density.HIGH),
        (100, Density.HIGH),
    ],
)
def test_density_boundaries(count: int, expected: Density) -> None:
    assert density_for_count(count) is expected


@pytest.mark.parametrize("count", [True, False, 1.0, "10", -1, 101, None])
def test_density_rejects_non_integer_or_out_of_range(count: object) -> None:
    with pytest.raises(ValueError):
        density_for_count(count)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update(vehicle_count=-1),
        lambda d: d.update(vehicle_count=101),
        lambda d: d.update(vehicle_count=True, traffic_density="LOW"),
        lambda d: d.update(vehicle_count=25.0),
        lambda d: d.update(vehicle_count="25"),
        lambda d: d.update(traffic_density="MEDIUM"),
        lambda d: d.update(traffic_density="HIGH "),
        lambda d: d.update(sequence=-1),
        lambda d: d.update(schema="traffic.observation.v2"),
        lambda d: d.update(domain_id="intersection-c"),
        lambda d: d.update(domain_id="intersection-a/injected"),
        lambda d: d.update(resource_id="Sensor-B"),
        lambda d: d.update(resource_id="sensor+b"),
        lambda d: d.update(boot_id="not-a-uuid"),
        lambda d: d.update(observed_at="2026-12-15T15:00:00"),
        lambda d: d.update(observed_at="2026-12-15T15:00:00+01:00"),
        lambda d: d.update(extra_field="not allowed"),
    ],
)
def test_observation_rejects_invalid_payloads(mutator) -> None:
    data = copy.deepcopy(load_json("observation.valid.json"))
    mutator(data)
    with pytest.raises(ValidationError):
        Observation.model_validate_json(json.dumps(data))


def test_observation_is_frozen() -> None:
    observation = Observation.model_validate_json(
        (FIXTURE_DIR / "observation.valid.json").read_text(encoding="utf-8")
    )
    with pytest.raises(ValidationError):
        observation.vehicle_count = 10  # type: ignore[misc]


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update(target_domain="intersection-b"),
        lambda d: d.update(target_slot="Upstream"),
        lambda d: d.update(assignment_revision=0),
        lambda d: d.update(flow_uid="../escape"),
        lambda d: d.update(flow_uid="uid/with/slash"),
        lambda d: d.update(flow_uid="uid+plus"),
        lambda d: d.update(flow_uid="uid#hash"),
        lambda d: d.update(extra="field"),
        lambda d: d["observation"].update(vehicle_count=101),
    ],
)
def test_route_envelope_rejects_invalid_payloads(mutator) -> None:
    data = copy.deepcopy(load_json("route_envelope.valid.json"))
    mutator(data)
    with pytest.raises(ValidationError):
        validate_json(RouteEnvelope, data)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update(source_domain="intersection-a"),
        lambda d: d.update(role="agent"),
        lambda d: d.update(revision=0),
        lambda d: d.update(generation=-1),
        lambda d: d.update(max_age_seconds=0),
        lambda d: d.update(max_age_seconds=6),
        lambda d: d.update(lease_seconds=0),
        lambda d: d.update(lease_seconds=11),
        lambda d: d.update(lease_seconds=True),
        lambda d: d.update(source_topic="domains/intersection-b/resources/sensor-b/#"),
        lambda d: d.update(
            source_topic="domains/intersection-b/resources/sensor-b/observations "
        ),
        lambda d: d.update(
            ingress_topic="domains/intersection-a/federation/ingress/intersection-b/wrong/1"
        ),
        lambda d: d.update(ingress_topic="domains/intersection-a/federation/ingress/#"),
        lambda d: d["peer_endpoint"].update(host="https://intersection-a.lab"),
        lambda d: d["peer_endpoint"].update(host="intersection-a.lab/path"),
        lambda d: d["peer_endpoint"].update(host="intersection-a.lab:8883"),
        lambda d: d["peer_endpoint"].update(port=0),
        lambda d: d["peer_endpoint"].update(port=65536),
        lambda d: d["peer_endpoint"].update(port=True),
        lambda d: d.update(extra="field"),
    ],
)
def test_assignment_rejects_invalid_payloads(mutator) -> None:
    data = copy.deepcopy(load_json("assignment.destination.valid.json"))
    mutator(data)
    with pytest.raises(ValidationError):
        validate_json(Assignment, data)


def test_assignment_json_roundtrip() -> None:
    data = load_json("assignment.destination.valid.json")
    assignment = validate_json(Assignment, data)
    assert json.loads(assignment.model_dump_json()) == data


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "intersection-a.lab", "fd00::1"])
def test_endpoint_accepts_hostnames_and_ip_literals(host: str) -> None:
    endpoint = Endpoint(host=host, port=8883)
    assert endpoint.host == host


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update(session_id="not-a-uuid"),
        lambda d: d.update(uid="uid/with/slash"),
        lambda d: d.update(revision=0),
        lambda d: d.update(role="Destination"),
        lambda d: d.update(operation="delete"),
        lambda d: d.update(result="success"),
        lambda d: d.update(reason="x" * 257),
        lambda d: d.update(extra="field"),
    ],
)
def test_ack_rejects_invalid_payloads(mutator) -> None:
    data = copy.deepcopy(load_json("ack.valid.json"))
    mutator(data)
    with pytest.raises(ValidationError):
        validate_json(Ack, data)


def test_ack_wire_enums_are_lowercase() -> None:
    data = copy.deepcopy(load_json("ack.valid.json"))
    data.update(
        role="source",
        operation="remove",
        result="stale_revision",
        reason="revision withdrawn",
    )
    ack = validate_json(Ack, data)
    encoded = json.loads(ack.model_dump_json())
    assert encoded["role"] == "source"
    assert encoded["operation"] == "remove"
    assert encoded["result"] == "stale_revision"
    assert ack.operation is Operation.REMOVE
    assert ack.result is AckResult.STALE_REVISION


def test_nested_observation_serializes_wire_schema_key() -> None:
    """Regression: a nested Observation must emit ``schema``, not ``schema_``."""

    envelope = RouteEnvelope.model_validate_json(
        (FIXTURE_DIR / "route_envelope.valid.json").read_text(encoding="utf-8")
    )
    for dumped in (
        json.loads(envelope.model_dump_json()),
        envelope.model_dump(mode="json"),
    ):
        assert dumped["observation"]["schema"] == "traffic.observation.v1"
        assert "schema_" not in dumped["observation"]
    assert RouteEnvelope.model_validate_json(envelope.model_dump_json()) == envelope
