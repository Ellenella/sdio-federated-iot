"""Shared validation helpers for identifiers, hosts, and wire segments.

The implementation specification restricts ordinary IDs to lowercase letters,
digits, and single hyphens. Kubernetes flow UIDs are treated separately as
opaque but topic-segment-safe text.
"""

from __future__ import annotations

import ipaddress
import re

CANONICAL_DOMAINS = frozenset({"intersection-a", "intersection-b"})
OBSERVATION_SCHEMA = "traffic.observation.v1"
CAPABILITY_VEHICLE_COUNT = "vehicle-count"

_IDENTIFIER_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FLOW_UID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


def validate_identifier(value: object, field: str = "identifier") -> str:
    """Return a valid ordinary identifier or raise ValueError."""

    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not 1 <= len(value) <= 64 or _IDENTIFIER_RE.fullmatch(value) is None:
        raise ValueError(
            f"{field} must contain lowercase letters, digits, and single hyphens"
        )
    return value


def validate_domain(value: object, field: str = "domain") -> str:
    """Return a canonical domain ID or raise ValueError."""

    if not isinstance(value, str) or value not in CANONICAL_DOMAINS:
        raise ValueError(
            f"{field} must be one of {', '.join(sorted(CANONICAL_DOMAINS))}"
        )
    return value


def validate_flow_uid(value: object, field: str = "uid") -> str:
    """Validate an opaque Kubernetes UID that is safe as one MQTT segment."""

    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if _FLOW_UID_RE.fullmatch(value) is None:
        raise ValueError(
            f"{field} must be 1-128 ASCII topic-safe characters and start with "
            "a letter or digit"
        )
    return value


def validate_uuid_segment(value: object, field: str = "request_id") -> str:
    """Return a canonical lowercase UUID string suitable for a topic segment."""

    if not isinstance(value, str) or _UUID_RE.fullmatch(value.lower()) is None:
        raise ValueError(f"{field} must be a canonical UUID")
    return value.lower()


def validate_host(value: object, field: str = "host") -> str:
    """Validate a DNS hostname or IP literal without a port or scheme."""

    if not isinstance(value, str) or not value or len(value) > 253:
        raise ValueError(f"{field} must be a non-empty hostname or IP address")
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        pass
    if value.endswith("."):
        value = value[:-1]
    labels = value.split(".")
    if not labels or any(_HOST_LABEL_RE.fullmatch(label) is None for label in labels):
        raise ValueError(f"{field} must be a valid hostname or IP address")
    return value


def validate_ref_name(value: object, field: str = "credential_ref") -> str:
    """Validate the name of a local secret reference without resolving it."""

    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not 1 <= len(value) <= 128 or any(ch.isspace() for ch in value):
        raise ValueError(f"{field} must be a non-empty reference name without spaces")
    return value
