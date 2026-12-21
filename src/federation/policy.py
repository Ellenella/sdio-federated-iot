"""Default-deny federation policy evaluation (export must be explicit).

Local export permission and domain liveness are independent checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from federation.contracts import KIND_CONTROLLER_INPUT, OBSERVATION_SCHEMA, InventoryResource, ResourceKey
from federation.errors import PolicyDeniedError


@dataclass(frozen=True)
class FlowIntent:
    flow_uid: str
    generation: int
    source_domain: str
    source_resource: str
    destination_domain: str
    destination_target: str
    schema: str
    enabled: bool = True


@dataclass
class PolicyEngine:
    """Independent of domain liveness: missing export still denies."""

    allowed_schemas: frozenset[str] = frozenset({OBSERVATION_SCHEMA})

    def evaluate(
        self,
        intent: FlowIntent,
        *,
        source_inventory: Iterable[InventoryResource],
        destination_inventory: Iterable[InventoryResource] = (),
        destination_alive: bool,
        source_alive: bool,
    ) -> None:
        if not intent.enabled:
            raise PolicyDeniedError(f"flow {intent.flow_uid} disabled")
        if intent.schema not in self.allowed_schemas:
            raise PolicyDeniedError(f"schema not allowed: {intent.schema}")
        if intent.source_domain == intent.destination_domain:
            raise PolicyDeniedError("source and destination domains must differ")

        source = self._find(
            source_inventory, intent.source_domain, intent.source_resource
        )
        if source is None:
            raise PolicyDeniedError(
                f"source resource absent from approved inventory: "
                f"{intent.source_domain}/{intent.source_resource}"
            )
        if not source.exportable:
            raise PolicyDeniedError(
                f"source not exportable: {intent.source_domain}/{intent.source_resource}"
            )
        src_schema = (source.metadata or {}).get("schema")
        if src_schema is not None and src_schema != intent.schema:
            raise PolicyDeniedError(f"source schema {src_schema} does not match flow schema {intent.schema}")
        # Spec §6: target domain and input must be registered (controller-input with this slot).
        if not any(
            d.domain_id == intent.destination_domain and d.kind == KIND_CONTROLLER_INPUT
            and (d.metadata or {}).get("slot") == intent.destination_target
            for d in destination_inventory
        ):
            raise PolicyDeniedError(
                f"destination input not registered: {intent.destination_domain}/{intent.destination_target}"
            )
        # Liveness checked separately for discovery vs grant; grant path requires both.
        if not source_alive:
            raise PolicyDeniedError(f"source domain not live: {intent.source_domain}")
        if not destination_alive:
            raise PolicyDeniedError(
                f"destination domain not live: {intent.destination_domain}"
            )

    def may_disclose(
        self,
        *,
        resource: ResourceKey,
        inventory: Iterable[InventoryResource],
        board_eligible: bool,
        integrated: bool,
    ) -> bool:
        item = self._find(inventory, resource.domain_id, resource.resource_id)
        if item is None or not item.exportable:
            return False
        if integrated and not board_eligible:
            return False
        return True

    @staticmethod
    def _find(
        inventory: Iterable[InventoryResource], domain_id: str, resource_id: str
    ) -> Optional[InventoryResource]:
        for item in inventory:
            if item.domain_id == domain_id and item.resource_id == resource_id:
                return item
        return None
