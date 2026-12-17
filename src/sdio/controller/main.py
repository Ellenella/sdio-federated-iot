"""IOFlow reconciler entry point (single instance).

    python -m sdio.controller.main --config ~/.config/sdio/management.toml

- Joins Crossbar as ``sdio-reconciler`` over the Unix service socket and
  calls ONLY ``sync_intents`` / ``flow_status`` (router role ``reconciler``).
- Lists IOFlows with kubectl (``KubectlIOFlowClient``) and never touches
  SQLite. The synchronous reconciler and kubectl run on ONE worker thread;
  WAMP calls are marshalled back onto the asyncio loop.
- A failed list or RPC is logged and skipped. It is never sent as an empty
  snapshot, so the coordinator's intent authority lapses on its own timer.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import logging
from pathlib import Path
from typing import Any, Mapping

log = logging.getLogger("sdio.reconciler")


class WampCoordinatorAPI:
    """CoordinatorIntentAPI over a joined autobahn session (called from the worker thread)."""

    def __init__(self, session: Any, loop: asyncio.AbstractEventLoop, timeout_s: float = 5.0) -> None:
        self._session, self._loop, self._timeout = session, loop, timeout_s

    def _call(self, proc: str, payload: Mapping[str, Any]) -> Any:
        # The session must only be touched on its own loop thread: build the
        # call inside a coroutine that runs there, never in this worker thread.
        async def do_call() -> Any:
            return await asyncio.wait_for(self._session.call(proc, dict(payload)), self._timeout)

        fut = asyncio.run_coroutine_threadsafe(do_call(), self._loop)
        return fut.result(timeout=self._timeout + 1.0)

    def sync_intents(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        from federation.contracts import PROC_SYNC_INTENTS
        return self._call(PROC_SYNC_INTENTS, request)

    def flow_status(self, flow_uid: str) -> Mapping[str, Any]:
        from federation.contracts import PROC_FLOW_STATUS
        return self._call(PROC_FLOW_STATUS, {"flow_uid": flow_uid})


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - runtime only
    from autobahn.asyncio.component import Component, run as ab_run

    from federation.super_broker.main import _load_toml, _secret
    from federation.wamp_service import build_transport
    from sdio.kube_client import KubectlIOFlowClient
    from sdio.reconciler import IOFlowReconciler

    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--interval", type=float, default=None, help="seconds between full syncs")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = _load_toml(args.config)
    rcfg = cfg.get("reconciler", {})
    wamp = dict(cfg["wamp"])
    wamp["ticket_env"] = rcfg.get("ticket_env", "SDIO_TICKET_RECONCILER")
    wamp.pop("ticket_file", None)
    if rcfg.get("ticket_file"):
        wamp["ticket_file"] = rcfg["ticket_file"]
    interval = args.interval or float(rcfg.get("interval_s", 5.0))
    kubectl = KubectlIOFlowClient(kubectl=rcfg.get("kubectl", "kubectl"),
                                  impersonate=rcfg.get("kubectl_as", ""),
                                  kubeconfig=str(Path(rcfg["kubeconfig"]).expanduser()) if rcfg.get("kubeconfig") else "")
    worker = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdio-reconciler")

    comp = Component(
        transports=[build_transport(wamp["coordinator_transport"], ca_file=wamp.get("ca_file"))],
        realm=wamp["realm"],
        authentication={"ticket": {"authid": rcfg.get("authid", "sdio-reconciler"), "ticket": _secret(wamp)}},
    )

    @comp.on_join
    async def joined(session: Any, _details: Any) -> None:
        loop = asyncio.get_running_loop()
        rec = IOFlowReconciler(api=WampCoordinatorAPI(session, loop), client=kubectl)
        log.info("reconciler joined; full sync every %.1fs (epoch %s)", interval, rec.epoch)

        def one_pass() -> list:
            return rec.reconcile_all()

        last: dict[str, tuple] = {}  # log a flow only when its observable state changes
        try:
            while session.is_attached():
                try:
                    results = await loop.run_in_executor(worker, one_pass)
                    for r in results:
                        key = (r.phase.value, r.route_revision, r.reason, r.finalizer_removed)
                        if last.get(r.uid) != key:
                            last[r.uid] = key
                            log.info("flow %s phase=%s rev=%s reason=%s%s", r.uid, r.phase.value,
                                     r.route_revision, r.reason, " finalizer-removed" if r.finalizer_removed else "")
                    for gone in set(last) - {r.uid for r in results}:
                        last.pop(gone)
                        log.info("flow %s no longer listed", gone)
                except Exception as exc:  # noqa: BLE001 - not authoritative; retry next pass
                    log.warning("reconcile pass skipped (not authoritative): %s", exc)
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            log.info("reconciler stopping")

    ab_run([comp], log_level="info")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
