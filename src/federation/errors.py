"""Fail-closed management errors."""

from __future__ import annotations


class FederationError(Exception):
    """Base management-plane error."""


class FailClosedError(FederationError):
    """Persistence loss/corruption or unavailable authoritative state."""


class AuthorizationError(FederationError):
    """Denied WAMP/domain/policy action."""


class StaleFenceError(FederationError):
    """Stale session, revision, or ACK rejected by fencing."""


class PolicyDeniedError(FederationError):
    """Default-deny policy rejection."""


class SnapshotDeniedError(FederationError):
    """One-shot snapshot authorization failure."""


class BoardIneligibleError(FederationError):
    """Integrated board proof missing, expired, or mismatched."""


class NotAuthoritativeError(FederationError):
    """Poll/list failed; must not be treated as empty state."""


class StoreConflictError(FederationError):
    """Constraint violation (e.g. duplicate/ambiguous board mapping)."""


class BoardMappingRejectedError(FederationError):
    """Operator board mapping refused (not allowlisted, Device absent/unprovisioned,
    board ID not the one the provider recorded, or board already mapped)."""


class StaleSessionError(StaleFenceError):
    """Payload session is not the domain's current registration (sdio.error.stale_session)."""


class StaleRevisionError(StaleFenceError):
    """ACK for a revision that is unknown, retired or not offered to this session
    (sdio.error.stale_revision)."""
