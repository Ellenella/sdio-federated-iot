"""kubectl-backed IOFlow client (read + status/finalizer patches only).

Host-mode tested against local K3s (CRD + RBAC applied 2026-12-17). Set
``impersonate`` to the reconciler ServiceAccount so its least-privilege RBAC
(list/get/watch, patch, patch status) is what actually gates every call.

Every write is a JSON patch whose first ops ``test`` metadata.uid and
metadata.generation, so a patch computed for an old object/generation fails
(HTTP 422) instead of overwriting newer state; the next full reconcile
recomputes it. Spec is never written. Boards are never touched.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Sequence

from sdio.ioflow import IOFLOW_API_GROUP, IOFLOW_FINALIZER, IOFlowObject, IOFlowStatus

RESOURCE = f"ioflows.{IOFLOW_API_GROUP}"


class KubectlError(RuntimeError):
    pass


@dataclass
class KubectlIOFlowClient:
    kubectl: str = "kubectl"
    timeout_s: float = 10.0
    impersonate: str = ""  # tests/dev only: e.g. system:serviceaccount:sdio-system:sdio-reconciler
    kubeconfig: str = ""   # deployment: the reconciler ServiceAccount's own kubeconfig (least privilege)

    def _run(self, args: Sequence[str]) -> str:
        try:
            prefix = [f"--kubeconfig={self.kubeconfig}"] if self.kubeconfig else []
            prefix += [f"--as={self.impersonate}"] if self.impersonate else []
            out = subprocess.run([self.kubectl, *prefix, *args], capture_output=True, text=True,
                                 timeout=self.timeout_s, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise KubectlError(f"kubectl failed: {type(exc).__name__}") from exc
        if out.returncode != 0:
            # stderr may name objects but never contains kubeconfig secrets.
            raise KubectlError(out.stderr.strip()[:500])
        return out.stdout

    def list_ioflows(self) -> list[IOFlowObject]:
        data = json.loads(self._run(["get", RESOURCE, "--all-namespaces", "-o", "json",
                                     f"--request-timeout={int(self.timeout_s)}s"]))
        return [IOFlowObject.from_mapping(item) for item in data.get("items") or []]

    def _patch(self, obj: IOFlowObject, ops: list[dict[str, Any]], *, status: bool) -> None:
        pre = [
            {"op": "test", "path": "/metadata/uid", "value": obj.uid},
            {"op": "test", "path": "/metadata/generation", "value": obj.generation},
        ]
        args = ["patch", RESOURCE, obj.name, "-n", obj.namespace, "--type=json",
                "-p", json.dumps(pre + ops)]
        if status:
            args.append("--subresource=status")
        self._run(args)

    def patch_status(self, obj: IOFlowObject, status: IOFlowStatus) -> None:
        self._patch(obj, [{"op": "add", "path": "/status", "value": status.to_dict()}], status=True)

    def ensure_finalizer(self, obj: IOFlowObject) -> IOFlowObject:
        if IOFLOW_FINALIZER in obj.finalizers:
            return obj
        if obj.finalizers:
            ops = [{"op": "add", "path": "/metadata/finalizers/-", "value": IOFLOW_FINALIZER}]
        else:
            ops = [{"op": "add", "path": "/metadata/finalizers", "value": [IOFLOW_FINALIZER]}]
        self._patch(obj, ops, status=False)
        obj.finalizers.append(IOFLOW_FINALIZER)
        return obj

    def remove_finalizer(self, obj: IOFlowObject) -> None:
        if IOFLOW_FINALIZER not in obj.finalizers:
            return
        idx = obj.finalizers.index(IOFLOW_FINALIZER)
        ops = [
            {"op": "test", "path": f"/metadata/finalizers/{idx}", "value": IOFLOW_FINALIZER},
            {"op": "remove", "path": f"/metadata/finalizers/{idx}"},
        ]
        self._patch(obj, ops, status=False)
        obj.finalizers.remove(IOFLOW_FINALIZER)
