"""IOFlow reconciler entry point (single instance).

    python -m sdio.controller.main --config ~/.config/sdio/management.toml

- Joins Crossbar as ``sdio-reconciler`` over the Unix service socket and
  calls ONLY ``sync_intents`` / ``flow_status`` (router role ``reconciler``).
- Lists IOFlows with kubectl (``KubectlIOFlowClient``) and never touches
  SQLite. The synchronous reconciler and kubectl run on ONE worker thread;
  WAMP calls are marshalled back onto the asyncio loop.
- A failed list or RPC is logged and skipped. It is never sent as an empty
  snapshot, so the coordinator's intent authority lapses on its own timer.
- One pass loop runs for the whole process, joined or not. While the router is
  unreachable (cold boot, router restart) every RPC fails at once, so the
  reconciler's existing ManagementUnreachable / Degraded handling keeps the
  IOFlow status honest instead of leaving the last status in place. The
  transport reconnects by itself (``RECONNECT_POLICY``).
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import logging
from pathlib import Path
from typing import Any, Callable, Mapping

log = logging.getLogger("sdio.reconciler")
FIRST_JOIN_GRACE_S = 10.0


class RouterNotConnected(ConnectionError):
    """No attached router session: the coordinator is unreachable (never an empty result)."""


class WampCoordinatorAPI:
    """CoordinatorIntentAPI over the current autobahn session, if any (called from the worker
    thread). ``session_ref`` returns the joined session or None; it changes on reconnect."""

    def __init__(self, session_ref: Callable[[], Any], loop: asyncio.AbstractEventLoop,
                 timeout_s: float = 5.0) -> None:
        self._session_ref, self._loop, self._timeout = session_ref, loop, timeout_s

    def _call(self, proc: str, payload: Mapping[str, Any]) -> Any:
        # The session must only be touched on its own loop thread: build the
        # call inside a coroutine that runs there, never in this worker thread.
        async def do_call() -> Any:
            session = self._session_ref()
            if session is None or not session.is_attached():
                raise RouterNotConnected("router not connected")
            return await asyncio.wait_for(session.call(proc, dict(payload)), self._timeout)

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

    from autobahn.asyncio.util import get_or_create_event_loop

    loop = get_or_create_event_loop()  # the loop ab_run() will run
    current: dict[str, Any] = {"session": None}
    first_join = asyncio.Event()
    rec = IOFlowReconciler(api=WampCoordinatorAPI(lambda: current["session"], loop), client=kubectl)

    @comp.on_join
    async def joined(session: Any, _details: Any) -> None:
        current["session"] = session
        first_join.set()
        log.info("reconciler joined; full sync every %.1fs (epoch %s)", interval, rec.epoch)

    @comp.on_leave
    async def left(session: Any, _details: Any) -> None:
        if current["session"] is session:
            current["session"] = None

    @comp.on_disconnect
    async def disconnected(session: Any, *_args: Any, **_kw: Any) -> None:
        if current["session"] is session:
            current["session"] = None
        log.warning("reconciler lost the router connection; reconnecting (passes continue, "
                    "IOFlow status reports ManagementUnreachable)")

    async def passes() -> None:
        last: dict[str, tuple] = {}  # log a flow only when its observable state changes
        try:
            # Give the first connection a moment, so a normal start does not flash
            # ManagementUnreachable; after that, a missing router is reported as unreachable.
            try:
                await asyncio.wait_for(first_join.wait(), FIRST_JOIN_GRACE_S)
            except asyncio.TimeoutError:
                log.warning("no router session after %.0fs; reporting the coordinator unreachable "
                            "until it connects", FIRST_JOIN_GRACE_S)
            while True:
                try:
                    results = await loop.run_in_executor(worker, rec.reconcile_all)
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

    loop.create_task(passes())
    ab_run([comp], log_level="info")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
