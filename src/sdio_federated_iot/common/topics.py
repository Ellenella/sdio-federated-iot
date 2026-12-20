"""Canonical MQTT topic construction with strict segment validation."""

from __future__ import annotations

from .validation import (
    validate_domain,
    validate_flow_uid,
    validate_identifier,
    validate_uuid_segment,
)

DEFAULT_CONTROLLERS = {
    "intersection-a": "controller-a",
    "intersection-b": "controller-b",
}


def _controller_for(domain: str, controller: str | None) -> str:
    if controller is None:
        return DEFAULT_CONTROLLERS[domain]
    return validate_identifier(controller, "controller")


def _revision(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("revision must be an integer >= 1")
    return value


def local_observation(domain: str, resource: str) -> str:
    """Return the local sensor observation topic for a domain resource."""

    domain_id = validate_domain(domain)
    resource_id = validate_identifier(resource, "resource")
    return f"domains/{domain_id}/resources/{resource_id}/observations"


def peer_ingress(
    target_domain: str,
    source_domain: str,
    uid: str,
    revision: int,
) -> str:
    """Return the exact peer ingress topic for a flow UID and revision."""

    target = validate_domain(target_domain, "target_domain")
    source = validate_domain(source_domain, "source_domain")
    flow_uid = validate_flow_uid(uid, "uid")
    rev = _revision(revision)
    return f"domains/{target}/federation/ingress/{source}/{flow_uid}/{rev}"


def local_input(
    domain: str,
    slot: str,
    controller: str | None = None,
) -> str:
    """Return the stable local input topic for a controller slot."""

    domain_id = validate_domain(domain)
    slot_id = validate_identifier(slot, "slot")
    controller_id = _controller_for(domain_id, controller)
    return f"domains/{domain_id}/controllers/{controller_id}/inputs/{slot_id}"


def input_status(
    domain: str,
    slot: str,
    controller: str | None = None,
) -> str:
    """Return the status topic for a controller's stable input slot."""

    return f"{local_input(domain, slot, controller)}/status"


def light_command(domain: str, light: str) -> str:
    """Return the local traffic-light command topic."""

    domain_id = validate_domain(domain)
    light_id = validate_identifier(light, "light")
    return f"domains/{domain_id}/actuators/{light_id}/commands"


def light_state(domain: str, light: str) -> str:
    """Return the local traffic-light state topic."""

    domain_id = validate_domain(domain)
    light_id = validate_identifier(light, "light")
    return f"domains/{domain_id}/actuators/{light_id}/state"


def snapshot_request(domain: str) -> str:
    """Return the local correlated snapshot request topic."""

    domain_id = validate_domain(domain)
    return f"domains/{domain_id}/requests/snapshot"


def snapshot_response(domain: str, request_id: str) -> str:
    """Return the local correlated snapshot response topic."""

    domain_id = validate_domain(domain)
    request = validate_uuid_segment(request_id, "request_id")
    return f"domains/{domain_id}/responses/snapshot/{request}"
