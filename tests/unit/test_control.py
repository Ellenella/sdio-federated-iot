"""Contract tests for WAMP control-plane and snapshot payloads (spec §8).

Every ``tests/fixtures/contracts/*.json`` file is checked: the name prefix
before the first dot selects the model, ``*.valid.json`` must validate and
round-trip unchanged, ``*.invalid.json`` must be rejected.  Windows B and
Ubuntu can run the same fixtures against their own code.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from sdio_federated_iot.common.control import (
    DestinationRouteHealth,
    DiscoveryRequest,
    DiscoveryResponse,
    ErrorBody,
    LocalSnapshotRequest,
    PollRequest,
    PollResponse,
    ReadLocalRequest,
    RegistrationRequest,
    RegistrationResponse,
    SnapshotRequest,
    SnapshotResponse,
    SourceRouteHealth,
)
from sdio_federated_iot.common.errors import ErrorCode
from sdio_federated_iot.common.models import (
    Ack,
    Assignment,
    Observation,
    Operation,
    RouteEnvelope,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "contracts"

MODELS = {
    "observation": Observation,
    "route_envelope": RouteEnvelope,
    "assignment": Assignment,
    "ack": Ack,
    "registration_request": RegistrationRequest,
    "registration_response": RegistrationResponse,
    "poll_request": PollRequest,
    "poll_response": PollResponse,
    "discovery_request": DiscoveryRequest,
    "discovery_response": DiscoveryResponse,
    "snapshot_request": SnapshotRequest,
    "read_local_request": ReadLocalRequest,
    "snapshot_response": SnapshotResponse,
    "local_snapshot_request": LocalSnapshotRequest,
}

VALID = sorted(FIXTURE_DIR.glob("*.valid.json"))
INVALID = sorted(FIXTURE_DIR.glob("*.invalid.json"))


def drop_none(value):
    """Treat an omitted optional field and an explicit null as equivalent."""

    if isinstance(value, dict):
        return {k: drop_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [drop_none(v) for v in value]
    return value


def model_for(path: Path):
    return MODELS[path.name.split(".", 1)[0]]


def test_every_fixture_maps_to_a_model() -> None:
    assert len(VALID) >= 19 and len(INVALID) >= 22
    for path in VALID + INVALID:
        assert path.name.split(".", 1)[0] in MODELS, path.name


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.name)
def test_valid_fixture_validates_and_round_trips(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    model = model_for(path).model_validate_json(text)
    original = drop_none(json.loads(text))
    dumped = drop_none(json.loads(model.model_dump_json()))
    assert dumped == original
    assert "schema_" not in model.model_dump_json()


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.name)
def test_invalid_fixture_is_rejected(path: Path) -> None:
    with pytest.raises(ValidationError):
        model_for(path).model_validate_json(path.read_text(encoding="utf-8"))


def load(name: str):
    path = FIXTURE_DIR / name
    return model_for(path).model_validate_json(path.read_text(encoding="utf-8"))


def test_poll_route_health_is_discriminated_by_role() -> None:
    source = load("poll_request.valid.json")
    destination = load("poll_request.destination.valid.json")
    assert isinstance(source.route_health[0], SourceRouteHealth)
    assert isinstance(destination.route_health[0], DestinationRouteHealth)
    assert destination.route_health[0].last_valid_sample_age_ms == 320


def test_destination_route_health_allows_no_sample_yet() -> None:
    health = DestinationRouteHealth(
        uid="a3c95c21-6ea4-4fa2-b38c-142b78132968",
        revision=1,
        role="destination",
        accepted_count=0,
        last_valid_sample_age_ms=None,
    )
    assert json.loads(health.model_dump_json())["last_valid_sample_age_ms"] is None


def test_removal_ack_uses_operation_remove() -> None:
    ack = load("ack.removal.valid.json")
    assert ack.operation is Operation.REMOVE


def test_snapshot_response_serializes_only_the_present_branch() -> None:
    request_id = UUID("6f1c2a9e-4b7d-4e0a-9c3f-2d8e5b1a7c40")
    error = SnapshotResponse(
        request_id=request_id, error=ErrorBody(code=ErrorCode.TIMEOUT)
    )
    assert json.loads(error.model_dump_json()) == {
        "request_id": str(request_id),
        "error": {"code": "sdio.error.timeout"},
    }
    ok = load("snapshot_response.observation.valid.json")
    assert "error" not in json.loads(ok.model_dump_json())
    assert ok.observation.resource_id == "sensor-b"


def test_registration_rejects_inventory_beyond_bound() -> None:
    data = json.loads(
        (FIXTURE_DIR / "registration_request.valid.json").read_text(encoding="utf-8")
    )
    template = data["resources"][0]
    data["resources"] = [dict(template, id=f"sensor-{i}") for i in range(17)]
    with pytest.raises(ValidationError):
        RegistrationRequest.model_validate_json(json.dumps(data))


def test_poll_response_rejects_duplicate_route_role() -> None:
    data = json.loads(
        (FIXTURE_DIR / "poll_response.valid.json").read_text(encoding="utf-8")
    )
    data["assignments"].append(dict(data["assignments"][0]))
    with pytest.raises(ValidationError):
        PollResponse.model_validate_json(json.dumps(data))
