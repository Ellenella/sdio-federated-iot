"""IOFlow intent model.

Kubernetes owns IOFlow desired state. IOFlow is NOT a Crossplane managed resource.
Flow deletion must not delete its board.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Optional


IOFLOW_API_GROUP = "sdio.local"
IOFLOW_API_VERSION = "v1alpha1"
IOFLOW_KIND = "IOFlow"
IOFLOW_FINALIZER = "sdio.local/route-cleanup"


class FlowPhase(str, Enum):
    PENDING = "Pending"
    CONFIGURED = "Configured"
    DATA_FRESH = "DataFresh"
    DENIED = "Denied"
    INVALID = "Invalid"
    DEGRADED = "Degraded"
    CLEANUP = "Cleanup"


@dataclass(frozen=True)
class IOFlowSpec:
    source_domain: str
    source_resource: str
    destination_domain: str
    destination_target: str
    schema: str = "traffic.observation.v1"
    enabled: bool = True


@dataclass
class IOFlowStatus:
    phase: FlowPhase = FlowPhase.PENDING
    reason: str = ""
    observed_generation: Optional[int] = None
    route_revision: Optional[int] = None
    configured: bool = False
    data_fresh: bool = False
    cleanup_complete: bool = False
    # Kubernetes-style conditions ({type, status, reason, message, lastTransitionTime});
    # used for ManagementUnreachable (spec §10).
    conditions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase.value,
            "reason": self.reason,
            "observedGeneration": self.observed_generation,
            "routeRevision": self.route_revision,
            "configured": self.configured,
            "dataFresh": self.data_fresh,
            "cleanupComplete": self.cleanup_complete,
            "conditions": [dict(c) for c in self.conditions],
        }


@dataclass
class IOFlowObject:
    uid: str
    name: str
    namespace: str
    generation: int
    spec: IOFlowSpec
    status: IOFlowStatus = field(default_factory=IOFlowStatus)
    finalizers: list[str] = field(default_factory=list)
    deletion_timestamp: Optional[str] = None
    resource_version: Optional[str] = None

    @property
    def deleting(self) -> bool:
        return self.deletion_timestamp is not None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "IOFlowObject":
        meta = raw.get("metadata") or {}
        spec_raw = raw.get("spec") or {}
        status_raw = raw.get("status") or {}
        spec = IOFlowSpec(
            source_domain=str(spec_raw["sourceDomain"]),
            source_resource=str(spec_raw["sourceResource"]),
            destination_domain=str(spec_raw["destinationDomain"]),
            destination_target=str(spec_raw["destinationTarget"]),
            schema=str(spec_raw.get("schema", "traffic.observation.v1")),
            enabled=spec_raw.get("enabled", True) is True,
        )
        phase = FlowPhase(status_raw.get("phase", FlowPhase.PENDING.value))
        status = IOFlowStatus(
            phase=phase,
            reason=str(status_raw.get("reason", "")),
            observed_generation=status_raw.get("observedGeneration"),
            route_revision=status_raw.get("routeRevision"),
            configured=bool(status_raw.get("configured", False)),
            data_fresh=bool(status_raw.get("dataFresh", False)),
            cleanup_complete=bool(status_raw.get("cleanupComplete", False)),
            conditions=[dict(c) for c in status_raw.get("conditions") or [] if isinstance(c, Mapping)],
        )
        return cls(
            uid=str(meta["uid"]),
            name=str(meta["name"]),
            namespace=str(meta.get("namespace", "default")),
            generation=int(meta.get("generation", 1)),
            spec=spec,
            status=status,
            finalizers=list(meta.get("finalizers") or []),
            deletion_timestamp=meta.get("deletionTimestamp"),
            resource_version=meta.get("resourceVersion"),
        )
