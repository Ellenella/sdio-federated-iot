"""Read-only Stack4Things/Crossplane provider adapter.

No R09/R10 claim without real provider evidence.
Does not invent CRDs/kinds. Provider calls stay off the MQTT hot path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol

from federation.board_verifier import EvidenceObservation, EvidenceStatus
from federation.contracts import BoardMapping


@dataclass(frozen=True)
class ProviderInventory:
    """Sanitized inventory of an installed provider — no secrets."""

    installed: bool
    crd_names: tuple[str, ...] = ()
    package_or_image_refs: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    profile_ready_for_r09: bool = False


class KubernetesReadAPI(Protocol):
    def get_crds(self) -> list[str]: ...

    def get_packages_or_deployments(self) -> list[Mapping[str, Any]]: ...

    def get_managed_resource(
        self, api_version: str, kind: str, name: str, namespace: str
    ) -> Optional[Mapping[str, Any]]: ...


@dataclass
class ReadOnlyBoardAdapter:
    """Observe provider evidence for BoardVerifier. No creates/updates/deletes.

    Deliberately UNWIRED: the Stack4Things/Crossplane provider is not
    installed on this cluster (Gate 0), so its managed-resource kind, the
    field holding the external board ID and the live-board status source are
    unknown. Until they are verified against the installed CRDs/image and
    approved, every observation is a soft failure, which (by design) never
    produces eligibility. Integrated profile therefore cannot grant.
    """

    def observe(self, mapping: BoardMapping) -> EvidenceObservation:
        _ = mapping
        return EvidenceObservation(EvidenceStatus.SOFT_FAILURE,
                                   detail="provider adapter not wired (provider not verified)")


@dataclass
class InventoryScanner:
    """Read-only cluster scan for provider presence."""

    api: KubernetesReadAPI

    def scan(self) -> ProviderInventory:
        try:
            crds = tuple(sorted(self.api.get_crds()))
        except Exception as exc:  # noqa: BLE001
            return ProviderInventory(
                installed=False,
                notes=(f"CRD list failed: {exc}",),
                profile_ready_for_r09=False,
            )

        s4t_crds = tuple(
            n
            for n in crds
            if any(
                key in n.lower()
                for key in (
                    "stack4things",
                    "iotronic",
                    "board",
                    "lightning",
                    "crossplane",
                    "provider",
                )
            )
        )
        try:
            refs_raw = self.api.get_packages_or_deployments()
            refs = tuple(
                str(r.get("image") or r.get("package") or r.get("name") or r)
                for r in refs_raw
            )
        except Exception as exc:  # noqa: BLE001
            refs = ()
            note_extra = (f"package/deploy scan failed: {exc}",)
        else:
            note_extra = ()

        installed = len(s4t_crds) > 0
        notes = [
            "read-only scan only; no provider writes performed",
            "R09/R10 not claimed from inventory alone",
            *note_extra,
        ]
        if not installed:
            notes.append("no Crossplane/Stack4Things CRDs detected on this cluster")

        return ProviderInventory(
            installed=installed,
            crd_names=s4t_crds,
            package_or_image_refs=refs,
            notes=tuple(notes),
            profile_ready_for_r09=False,
        )


@dataclass
class KubectlReadAPI:
    """Thin wrapper around kubectl for read-only inventory (no writes)."""

    def get_crds(self) -> list[str]:
        import subprocess

        out = subprocess.check_output(
            ["kubectl", "get", "crds", "-o", "custom-columns=NAME:.metadata.name", "--no-headers"],
            text=True,
        )
        return [line.strip() for line in out.splitlines() if line.strip()]

    def get_packages_or_deployments(self) -> list[Mapping[str, Any]]:
        import json
        import subprocess

        # Prefer Crossplane packages if present; otherwise empty.
        try:
            out = subprocess.check_output(
                ["kubectl", "get", "providers.pkg.crossplane.io", "-o", "json"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            items = json.loads(out).get("items") or []
            return [
                {
                    "name": i.get("metadata", {}).get("name"),
                    "package": (i.get("spec") or {}).get("package"),
                }
                for i in items
            ]
        except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError):
            return []

    def get_managed_resource(
        self, api_version: str, kind: str, name: str, namespace: str
    ) -> Optional[Mapping[str, Any]]:
        import json
        import subprocess

        try:
            out = subprocess.check_output(
                [
                    "kubectl",
                    "get",
                    f"{kind}.{api_version.split('/')[0]}",
                    name,
                    "-n",
                    namespace,
                    "-o",
                    "json",
                ],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            return json.loads(out)
        except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError):
            return None
