"""Unit tests for canonical topic construction and injection rejection."""

from __future__ import annotations

import pytest

from sdio_federated_iot.common.topics import (
    input_status,
    light_command,
    light_state,
    local_input,
    local_observation,
    peer_ingress,
    snapshot_request,
    snapshot_response,
)

UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"
REQUEST_ID = "123e4567-e89b-42d3-a456-426614174000"


def test_canonical_topics() -> None:
    assert (
        local_observation("intersection-b", "sensor-b")
        == "domains/intersection-b/resources/sensor-b/observations"
    )
    assert (
        peer_ingress("intersection-a", "intersection-b", UID, 1)
        == f"domains/intersection-a/federation/ingress/intersection-b/{UID}/1"
    )
    assert (
        local_input("intersection-a", "upstream-traffic")
        == "domains/intersection-a/controllers/controller-a/inputs/upstream-traffic"
    )
    assert (
        local_input("intersection-b", "upstream-traffic", "controller-b")
        == "domains/intersection-b/controllers/controller-b/inputs/upstream-traffic"
    )
    assert (
        input_status("intersection-a", "upstream-traffic")
        == "domains/intersection-a/controllers/controller-a/inputs/upstream-traffic/status"
    )
    assert (
        light_command("intersection-a", "light-a")
        == "domains/intersection-a/actuators/light-a/commands"
    )
    assert (
        light_state("intersection-a", "light-a")
        == "domains/intersection-a/actuators/light-a/state"
    )
    assert (
        snapshot_request("intersection-a")
        == "domains/intersection-a/requests/snapshot"
    )
    assert (
        snapshot_response("intersection-a", REQUEST_ID)
        == f"domains/intersection-a/responses/snapshot/{REQUEST_ID}"
    )


def test_snapshot_response_requires_canonical_uuid_and_normalizes_case() -> None:
    assert snapshot_response("intersection-a", REQUEST_ID.upper()).endswith(
        REQUEST_ID
    )
    with pytest.raises(ValueError):
        snapshot_response("intersection-a", "not-a-uuid")


@pytest.mark.parametrize(
    "domain",
    ["intersection-c", "Intersection-A", "intersection-a/other", "", "a", "a+"],
)
def test_domain_validation_rejects_invalid_values(domain: str) -> None:
    with pytest.raises(ValueError):
        local_observation(domain, "sensor-a")


@pytest.mark.parametrize(
    "identifier",
    ["Sensor-A", "sensor/a", "sensor+a", "sensor#a", "sensor a", "-sensor", "sensor-", "", "sensor--a"],
)
def test_identifier_validation_rejects_invalid_values(identifier: str) -> None:
    with pytest.raises(ValueError):
        local_observation("intersection-a", identifier)
    with pytest.raises(ValueError):
        local_input("intersection-a", identifier)


@pytest.mark.parametrize(
    "uid",
    ["uid/with/slash", "uid+plus", "uid#hash", " uid", "uid ", "", "-leading", "uid\n"],
)
def test_peer_ingress_rejects_unsafe_flow_uid(uid: str) -> None:
    with pytest.raises(ValueError):
        peer_ingress("intersection-a", "intersection-b", uid, 1)


@pytest.mark.parametrize("revision", [0, -1, True, 1.0, "1"])
def test_peer_ingress_rejects_invalid_revision(revision: object) -> None:
    with pytest.raises(ValueError):
        peer_ingress("intersection-a", "intersection-b", UID, revision)  # type: ignore[arg-type]


def test_light_builder_rejects_invalid_light_id() -> None:
    with pytest.raises(ValueError):
        light_command("intersection-a", "light/#")
    with pytest.raises(ValueError):
        light_state("intersection-a", "Light-A")
