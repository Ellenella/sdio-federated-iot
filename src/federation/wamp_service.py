"""WAMP binding for the coordinator (provisional-ubuntu-v1).

Two layers:
1. ``CallerBinder`` + ``CoordinatorRpc``: pure, synchronous, isolated-tested.
   Identity comes ONLY from router-disclosed caller details (authid,
   authrole, session). Crossbar must be configured with disclose.caller=true
   on every coordinator procedure; missing disclosure is denied.
2. ``run()``: asyncio/autobahn runner (exercised by tests/hostmode against
   a real Crossbar router). All coordinator work runs on ONE dedicated
   thread (single SQLite writer); the asyncio loop only awaits, so lease
   timers and the tick loop stay responsive.

Errors are returned as WAMP errors with stable URIs so agents can
distinguish denial/staleness/fail-closed from an empty authoritative state.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from federation.contracts import (
    COORDINATOR_CALLABLE_BY_AGENT,
    COORDINATOR_CALLABLE_BY_OPERATOR,
    COORDINATOR_CALLABLE_BY_RECONCILER,
    PROC_ACK_ROUTE,
    PROC_DISCOVER,
    PROC_FLOW_STATUS,
    PROC_OP_BOARD_STATUS,
    PROC_OP_LIST_BOARD_MAPPINGS,
    PROC_OP_REMOVE_BOARD_MAPPING,
    PROC_OP_SET_BOARD_MAPPING,
    PROC_POLL_ASSIGNMENTS,
    PROC_REGISTER,
    PROC_REQUEST_SNAPSHOT,
    PROC_SYNC_INTENTS,
    ROLE_AGENT,
    ROLE_COORDINATOR,
    ROLE_OPERATOR,
    ROLE_RECONCILER,
    SNAPSHOT_MAX_TIMEOUT_S,
    SessionInfo,
    SnapshotRequest,
    agent_read_local_uri,
    is_valid_ident,
    router_agent_role,
)
from federation.errors import (
    AuthorizationError,
    BoardIneligibleError,
    BoardMappingRejectedError,
    FailClosedError,
    PolicyDeniedError,
    SnapshotDeniedError,
    StaleFenceError,
    StoreConflictError,
)

log = logging.getLogger("sdio.coordinator.wamp")

ERR_NOT_AUTHORIZED = "sdio.error.not_authorized"
ERR_STALE = "sdio.error.stale"
ERR_FAIL_CLOSED = "sdio.error.fail_closed"
ERR_INVALID = "sdio.error.invalid_argument"
ERR_DENIED = "sdio.error.denied"
ERR_TIMEOUT = "sdio.error.timeout"


class RpcError(Exception):
    def __init__(self, uri: str, message: str) -> None:
        super().__init__(message)
        self.uri = uri
        self.message = message


@dataclass(frozen=True)
class Principal:
    authid: str
    role: str        # logical role: agent | coordinator | reconciler | operator
    domain_id: str   # agent domain, or the authid for service principals

    @property
    def router_role(self) -> str:
        return router_agent_role(self.domain_id) if self.role == ROLE_AGENT else self.role


def default_principals() -> dict[str, Principal]:
    """Lab principals; authids equal the domain ids for agents."""
    return {
        "intersection-a": Principal("intersection-a", ROLE_AGENT, "intersection-a"),
        "intersection-b": Principal("intersection-b", ROLE_AGENT, "intersection-b"),
        "sdio-coordinator": Principal("sdio-coordinator", ROLE_COORDINATOR, "sdio-coordinator"),
        "sdio-reconciler": Principal("sdio-reconciler", ROLE_RECONCILER, "sdio-reconciler"),
        "sdio-operator": Principal("sdio-operator", ROLE_OPERATOR, "sdio-operator"),
    }


@dataclass
class CallerBinder:
    principals: Mapping[str, Principal]

    def bind(self, caller_authid: Optional[str], caller_authrole: Optional[str],
             caller_session: Optional[int | str]) -> SessionInfo:
        if not caller_authid or not caller_authrole or caller_session in (None, ""):
            raise RpcError(ERR_NOT_AUTHORIZED, "caller disclosure required")
        p = self.principals.get(caller_authid)
        if p is None:
            raise RpcError(ERR_NOT_AUTHORIZED, "unknown principal")
        if caller_authrole != p.router_role:
            raise RpcError(ERR_NOT_AUTHORIZED, "authrole does not match principal")
        return SessionInfo(domain_id=p.domain_id, session_id=str(caller_session),
                           authid=caller_authid, authrole=p.role)


def _map_errors(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except RpcError:
        raise
    except AuthorizationError as exc:
        raise RpcError(ERR_NOT_AUTHORIZED, str(exc)) from exc
    except (StaleFenceError, StoreConflictError) as exc:
        raise RpcError(ERR_STALE, str(exc)) from exc
    except FailClosedError as exc:
        raise RpcError(ERR_FAIL_CLOSED, "coordinator fail-closed") from exc
    except (SnapshotDeniedError, PolicyDeniedError, BoardIneligibleError, BoardMappingRejectedError) as exc:
        raise RpcError(ERR_DENIED, str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise RpcError(ERR_INVALID, f"invalid argument: {type(exc).__name__}") from exc


@dataclass
class CoordinatorRpc:
    """Synchronous handlers; each takes the bound SessionInfo + payload."""

    coordinator: Any
    snapshots: Any = None
    # S4TMappingAuthority (integrated profile) or None: then mappings cannot be set.
    mapping_authority: Any = None

    def resolve_mapping(self, caller: SessionInfo, payload: Mapping[str, Any]) -> tuple[str, str, str]:
        """Operator set_board_mapping step 1 (runs OFF the writer thread: it reads the
        Device). Returns the identity from the allowlisted Device, never from payload."""
        if caller.authrole != ROLE_OPERATOR:
            raise RpcError(ERR_NOT_AUTHORIZED, "only the operator may change board mappings")
        if not isinstance(payload, Mapping):
            raise RpcError(ERR_INVALID, "payload must be an object")
        if self.mapping_authority is None:
            raise RpcError(ERR_DENIED, "board mappings need the integrated profile (no mapping authority)")
        def go() -> tuple[str, str, str]:
            device = payload["device"]
            board = payload.get("board_id")
            if not isinstance(device, str) or (board is not None and not isinstance(board, str)):
                raise TypeError("device/board_id must be strings")
            return self.mapping_authority.resolve(device, board)
        return _map_errors(go)

    def dispatch(self, procedure: str, caller: SessionInfo, payload: Mapping[str, Any], *,
                 resolved: Optional[tuple[str, str, str]] = None) -> Any:
        allowed = {ROLE_AGENT: COORDINATOR_CALLABLE_BY_AGENT, ROLE_RECONCILER: COORDINATOR_CALLABLE_BY_RECONCILER,
                   ROLE_OPERATOR: COORDINATOR_CALLABLE_BY_OPERATOR}.get(caller.authrole)
        if allowed is None:
            raise RpcError(ERR_NOT_AUTHORIZED, "role may not call coordinator procedures")
        if procedure not in allowed:
            raise RpcError(ERR_NOT_AUTHORIZED, f"procedure not allowed for {caller.authrole}")
        if not isinstance(payload, Mapping):
            raise RpcError(ERR_INVALID, "payload must be an object")
        if procedure == PROC_OP_SET_BOARD_MAPPING and resolved is None:
            raise RpcError(ERR_INVALID, "set_board_mapping requires a resolved Device identity")
        c = self.coordinator
        handlers: dict[str, Callable[[], Any]] = {
            PROC_REGISTER: lambda: c.register(caller, list(payload.get("inventory") or [])),
            PROC_POLL_ASSIGNMENTS: lambda: c.poll_assignments(caller).to_wire(),
            PROC_ACK_ROUTE: lambda: c.ack_route(caller, payload),
            PROC_DISCOVER: lambda: c.discover(caller),
            PROC_SYNC_INTENTS: lambda: c.sync_intents(caller, payload),
            PROC_FLOW_STATUS: lambda: c.flow_status(caller, str(payload["flow_uid"])),
            PROC_OP_SET_BOARD_MAPPING: lambda: c.operator_set_board_mapping(
                caller, str(payload["domain_id"]), str(payload["resource_id"]), resolved),  # type: ignore[arg-type]
            PROC_OP_REMOVE_BOARD_MAPPING: lambda: c.operator_remove_board_mapping(
                caller, str(payload["domain_id"]), str(payload["resource_id"])),
            PROC_OP_LIST_BOARD_MAPPINGS: lambda: c.operator_list_board_mappings(caller),
            PROC_OP_BOARD_STATUS: lambda: c.operator_board_status(
                caller, str(payload["domain_id"]), str(payload["resource_id"])),
        }
        h = handlers.get(procedure)
        if h is None:
            raise RpcError(ERR_NOT_AUTHORIZED, "unknown procedure")
        return _map_errors(h)

    def authorize_snapshot(self, caller: SessionInfo, payload: Mapping[str, Any]) -> SnapshotRequest:
        if self.snapshots is None:
            raise RpcError(ERR_DENIED, "snapshots disabled")
        def build() -> SnapshotRequest:
            req = SnapshotRequest(
                requester_domain=caller.domain_id,
                requester_session=caller.session_id,
                source_domain=str(payload["source_domain"]),
                source_resource=str(payload["source_resource"]),
                correlation_id=str(payload["correlation_id"]),
                timeout_seconds=min(float(payload.get("timeout_seconds", 2.0)), SNAPSHOT_MAX_TIMEOUT_S),
            )
            if not (is_valid_ident(req.source_domain) and is_valid_ident(req.source_resource)):
                raise SnapshotDeniedError("snapshot denied")
            self.snapshots.authorize(caller, req)
            return req
        return _map_errors(build)


# --------------------------------------------------------------------------
# Network runner (host-mode tested against Crossbar 26.11.x).
# --------------------------------------------------------------------------
def build_transport(endpoint: str, *, ca_file: Optional[str] = None) -> dict[str, Any]:
    """Autobahn transport config for ``unix:/path`` (service socket, no TLS:
    the socket is local-only and protected by directory permissions) or
    ``wss://host:port/path`` (TLS verified against ``ca_file``, hostname on).
    Plain ``ws://`` over TCP is refused."""
    import ssl

    if endpoint.startswith("unix:"):
        path = endpoint[len("unix:"):]
        if not path.startswith("/"):
            raise ValueError("unix transport needs an absolute path")
        return {"type": "websocket", "url": "ws://localhost/ws",
                "endpoint": {"type": "unix", "path": path}}
    if endpoint.startswith("wss://"):
        if not ca_file:
            raise ValueError("wss transport requires ca_file (verification is never disabled)")
        tls = ssl.create_default_context(cafile=ca_file)  # CERT_REQUIRED + check_hostname
        return {"type": "websocket", "url": endpoint, "endpoint": {"tls": tls}}
    raise ValueError("transport must be unix:/abs/path or wss://...")


def run(coordinator: Any, snapshots: Any, *, transport: Mapping[str, Any], realm: str, authid: str,
        ticket: str, principals: Optional[Mapping[str, Principal]] = None,
        tick_interval_s: float = 1.0, mapping_authority: Any = None) -> None:  # pragma: no cover - router
    from autobahn.asyncio.component import Component, run as ab_run  # type: ignore[import-not-found]
    from autobahn.wamp.exception import ApplicationError  # type: ignore[import-not-found]
    from autobahn.wamp.types import RegisterOptions  # type: ignore[import-not-found]

    binder = CallerBinder(principals or default_principals())
    rpc = CoordinatorRpc(coordinator, snapshots, mapping_authority)
    resolver = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdio-resolve")
    writer = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdio-writer")

    comp = Component(
        transports=[dict(transport)],
        realm=realm,
        authentication={"ticket": {"authid": authid, "ticket": ticket}},
    )

    async def on_writer(fn: Callable[[], Any]) -> Any:
        return await asyncio.get_running_loop().run_in_executor(writer, fn)

    def wrap(proc: str):
        async def handler(payload: Mapping[str, Any] | None = None, details: Any = None) -> Any:
            try:
                caller = binder.bind(getattr(details, "caller_authid", None),
                                     getattr(details, "caller_authrole", None),
                                     getattr(details, "caller", None))
                resolved = None
                if proc == PROC_OP_SET_BOARD_MAPPING:
                    resolved = await asyncio.get_running_loop().run_in_executor(
                        resolver, lambda: rpc.resolve_mapping(caller, payload or {}))
                return await on_writer(lambda: rpc.dispatch(proc, caller, payload or {}, resolved=resolved))
            except RpcError as exc:
                raise ApplicationError(exc.uri, exc.message)
        return handler

    @comp.on_join
    async def joined(session: Any, _details: Any) -> None:
        log.info("coordinator joined realm=%s as %s; registering procedures", realm, authid)
        opts = RegisterOptions(details_arg="details", match="exact")
        for proc in sorted(COORDINATOR_CALLABLE_BY_AGENT | COORDINATOR_CALLABLE_BY_RECONCILER
                           | COORDINATOR_CALLABLE_BY_OPERATOR):
            if proc == PROC_REQUEST_SNAPSHOT:
                continue
            await session.register(wrap(proc), proc, options=opts)

        async def snapshot(payload: Mapping[str, Any] | None = None, details: Any = None) -> Any:
            try:
                caller = binder.bind(getattr(details, "caller_authid", None),
                                     getattr(details, "caller_authrole", None),
                                     getattr(details, "caller", None))
                req = await on_writer(lambda: rpc.authorize_snapshot(caller, payload or {}))
                try:
                    obs = await asyncio.wait_for(
                        session.call(agent_read_local_uri(req.source_domain), {
                            "resource_id": req.source_resource, "correlation_id": req.correlation_id}),
                        timeout=req.timeout_seconds)
                except asyncio.TimeoutError:
                    raise RpcError(ERR_TIMEOUT, "snapshot timed out")
                return _map_errors(lambda: snapshots.finish(req, obs).observation)
            except RpcError as exc:
                raise ApplicationError(exc.uri, exc.message)
        await session.register(snapshot, PROC_REQUEST_SNAPSHOT, options=opts)

        async def ticker() -> None:
            while True:
                try:
                    await on_writer(coordinator.tick)
                except FailClosedError:
                    log.error("coordinator fail-closed; ticks stopped granting")
                except Exception:  # noqa: BLE001
                    log.exception("tick failed")
                await asyncio.sleep(tick_interval_s)
        asyncio.get_running_loop().create_task(ticker())
        log.info("coordinator ready")

    ab_run([comp], log_level="info")
