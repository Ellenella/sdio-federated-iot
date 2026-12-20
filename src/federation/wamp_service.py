"""WAMP binding for the coordinator (sdio-spec-v1, implementation specification §8).

Two layers:
1. ``CallerBinder`` + ``CoordinatorRpc``: pure, synchronous, isolated-tested.
   Identity comes ONLY from router-disclosed caller details (authid, authrole,
   session). Crossbar must be configured with disclose.caller=true on every
   coordinator procedure; missing disclosure is denied. Agent payloads are
   validated/translated by ``federation.wire``; a domain's procedures are the exact
   URIs ``sdio.domain.{a|b}.<op>``, so the authenticated route establishes identity.
2. ``run()``: asyncio/autobahn runner (exercised by tests/hostmode against
   a real Crossbar router). All coordinator work runs on ONE dedicated
   thread (single SQLite writer); the asyncio loop only awaits, so lease
   timers and the tick loop stay responsive.

Spec sessions: ``register`` issues a UUID ``session_id`` bound to the router session
that registered. Poll/ack/discover/snapshot must carry that UUID from that same router
session; anything else is ``sdio.error.stale_session`` (re-register). A coordinator
restart forgets all bindings, so every agent must register again (spec §9.1).

Errors are WAMP errors with the spec URIs (``sdio.error.invalid / denied /
unavailable / stale_session / stale_revision / slot_conflict / timeout``) so agents can
tell denial/staleness/unavailability from an empty authoritative assignment set.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from federation import wire
from federation.contracts import (
    AGENT_OPS,
    COORDINATOR_CALLABLE_BY_OPERATOR,
    COORDINATOR_CALLABLE_BY_RECONCILER,
    DEFAULT_MAX_AGE_S,
    DEFAULT_PEER_ENDPOINTS,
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
    SNAPSHOT_RPC_TIMEOUT_S,
    AckKind,
    PollOutcomeKind,
    RouteAck,
    RouteRole,
    SessionInfo,
    SnapshotRequest,
    agent_read_local_uri,
    domain_proc_uri,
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
    StaleSessionError,
    StoreConflictError,
)

log = logging.getLogger("sdio.coordinator.wamp")

ERR_INVALID = wire.ERR_INVALID
ERR_DENIED = wire.ERR_DENIED
ERR_UNAVAILABLE = wire.ERR_UNAVAILABLE
ERR_STALE_SESSION = wire.ERR_STALE_SESSION
ERR_STALE_REVISION = wire.ERR_STALE_REVISION
ERR_TIMEOUT = wire.ERR_TIMEOUT
# Backwards-compatible names (operator CLI / older tests).
ERR_NOT_AUTHORIZED = ERR_DENIED
ERR_STALE = ERR_STALE_REVISION
ERR_FAIL_CLOSED = ERR_UNAVAILABLE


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
            raise RpcError(ERR_DENIED, "caller disclosure required")
        p = self.principals.get(caller_authid)
        if p is None:
            raise RpcError(ERR_DENIED, "unknown principal")
        if caller_authrole != p.router_role:
            raise RpcError(ERR_DENIED, "authrole does not match principal")
        return SessionInfo(domain_id=p.domain_id, session_id=str(caller_session),
                           authid=caller_authid, authrole=p.role)


def _map_errors(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except RpcError:
        raise
    except wire.WireError as exc:
        raise RpcError(exc.code, str(exc)) from exc
    except StaleSessionError as exc:
        raise RpcError(ERR_STALE_SESSION, str(exc)) from exc
    except (StaleFenceError, StoreConflictError) as exc:
        raise RpcError(ERR_STALE_REVISION, str(exc)) from exc
    except AuthorizationError as exc:
        raise RpcError(ERR_DENIED, str(exc)) from exc
    except FailClosedError as exc:
        raise RpcError(ERR_UNAVAILABLE, "coordinator fail-closed") from exc
    except (SnapshotDeniedError, PolicyDeniedError, BoardIneligibleError, BoardMappingRejectedError) as exc:
        raise RpcError(ERR_DENIED, str(exc)) from exc
    except (KeyError, ValueError, TypeError) as exc:
        raise RpcError(ERR_INVALID, f"invalid argument: {type(exc).__name__}") from exc


@dataclass
class CoordinatorRpc:
    """Synchronous handlers; each takes the router-bound SessionInfo + payload."""

    coordinator: Any
    snapshots: Any = None
    # S4TMappingAuthority (integrated profile) or None: then mappings cannot be set.
    mapping_authority: Any = None
    peer_endpoints: Mapping[str, tuple[str, int]] = field(default_factory=lambda: dict(DEFAULT_PEER_ENDPOINTS))
    max_age_seconds: int = DEFAULT_MAX_AGE_S
    # domain -> (router session id, spec session UUID)
    _bindings: dict[str, tuple[str, str]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # ------------------------------------------------------------ spec sessions
    def spec_caller(self, router_caller: SessionInfo, session_id: str) -> SessionInfo:
        """The coordinator-side identity of a spec call: the bound UUID session. A UUID
        that is not the current binding of THIS router session is stale."""
        with self._lock:
            bound = self._bindings.get(router_caller.domain_id)
        if bound is None or bound != (router_caller.session_id, session_id):
            raise StaleSessionError("session_id is not this connection's current registration; register again")
        return SessionInfo(domain_id=router_caller.domain_id, session_id=session_id,
                           authid=router_caller.authid, authrole=router_caller.authrole)

    def forget_router_session(self, router_session: str) -> None:
        with self._lock:
            for d, (rs, _sid) in list(self._bindings.items()):
                if rs == router_session:
                    del self._bindings[d]

    # ------------------------------------------------------------ agent ops
    def _register(self, caller: SessionInfo, payload: Any) -> dict[str, Any]:
        _instance, inventory = wire.parse_registration(payload)
        sid = str(uuid.uuid4())
        spec_caller = SessionInfo(domain_id=caller.domain_id, session_id=sid,
                                  authid=caller.authid, authrole=caller.authrole)
        try:
            self.coordinator.register(spec_caller, inventory)
        except StaleFenceError as exc:
            raise StaleSessionError(str(exc)) from exc
        with self._lock:
            self._bindings[caller.domain_id] = (caller.session_id, sid)
        return wire.registration_response(sid)

    def _poll(self, caller: SessionInfo, payload: Any) -> dict[str, Any]:
        req = wire.parse_poll(payload)
        sc = self.spec_caller(caller, req.session_id)
        result = self.coordinator.poll_assignments(sc)
        if result.outcome is PollOutcomeKind.NOT_REGISTERED:
            raise StaleSessionError(result.detail)
        if result.outcome is not PollOutcomeKind.OK:
            # Never an empty authoritative set: the agent keeps its current deadlines.
            raise RpcError(ERR_UNAVAILABLE, result.detail or "poll not authoritative")
        self.coordinator.record_health(sc, req.sensor_health, req.route_health)
        out = []
        for a in result.assignments:
            ep = self.peer_endpoints.get(a.destination_domain)
            if ep is None:
                log.warning("no peer endpoint configured for %s; assignment withheld", a.destination_domain)
                continue
            out.append(wire.assignment_to_wire(a, peer_endpoint=ep, max_age_seconds=self.max_age_seconds))
        return wire.poll_response(sc.session_id, out)

    def _ack(self, caller: SessionInfo, payload: Any) -> dict[str, Any]:
        a = wire.parse_ack(payload)
        sc = self.spec_caller(caller, a["session_id"])
        self.coordinator.allocator.apply_ack(RouteAck(
            flow_uid=a["uid"], route_revision=a["revision"], role=RouteRole(a["role"]),
            kind=AckKind.INSTALL if a["operation"] == "install" else AckKind.REMOVAL,
            domain_id=sc.domain_id, session_id=sc.session_id, result=a["result"], reason=a["reason"]))
        return {}

    def _discover(self, caller: SessionInfo, payload: Any) -> dict[str, Any]:
        d = wire.parse_discovery(payload)
        sc = self.spec_caller(caller, d["session_id"])
        found = self.coordinator.discover_resources(sc, d["source_domain"], d["capability"], d["schema"])
        return {"resources": [wire.discovered_resource(dom, rid, avail)
                              for dom, rid, avail in found[:wire.MAX_DISCOVERED_RESOURCES]]}

    def authorize_snapshot(self, caller: SessionInfo, payload: Any) -> tuple[SessionInfo, SnapshotRequest]:
        """Step 1 of spec §8.1 snapshot (writer thread): validate + authorize. Raises
        RpcError for invalid/stale requests; policy denial raises SnapshotDeniedError."""
        def go() -> tuple[SessionInfo, SnapshotRequest]:
            if self.snapshots is None:
                raise SnapshotDeniedError("snapshots disabled")
            s = wire.parse_snapshot(payload)
            sc = self.spec_caller(caller, s["session_id"])
            req = SnapshotRequest(requester_domain=sc.domain_id, requester_session=sc.session_id,
                                  source_domain=s["source_domain"], source_resource=s["resource_id"],
                                  correlation_id=s["request_id"], timeout_seconds=SNAPSHOT_RPC_TIMEOUT_S)
            return sc, req
        sc, req = _map_errors(go)
        self.snapshots.authorize(sc, req)  # SnapshotDeniedError -> error body, not WAMP error
        return sc, req

    # ------------------------------------------------------------ dispatch
    def dispatch(self, procedure: str, caller: SessionInfo, payload: Any, *,
                 resolved: Optional[tuple[str, str, str]] = None, uri_domain: Optional[str] = None) -> Any:
        """``procedure`` is a logical agent op (with ``uri_domain`` = the domain of the
        exact URI it arrived on) or an exact reconciler/operator URI."""
        if procedure in AGENT_OPS:
            if caller.authrole != ROLE_AGENT:
                raise RpcError(ERR_DENIED, "only agents call domain procedures")
            if uri_domain != caller.domain_id:
                raise RpcError(ERR_DENIED, "wrong domain: another domain's procedure")
            handlers: dict[str, Callable[[], Any]] = {
                PROC_REGISTER: lambda: self._register(caller, payload),
                PROC_POLL_ASSIGNMENTS: lambda: self._poll(caller, payload),
                PROC_ACK_ROUTE: lambda: self._ack(caller, payload),
                PROC_DISCOVER: lambda: self._discover(caller, payload),
            }
            h = handlers.get(procedure)
            if h is None:
                raise RpcError(ERR_DENIED, "snapshot is handled by the async runner")
            return _map_errors(h)
        allowed = {ROLE_RECONCILER: COORDINATOR_CALLABLE_BY_RECONCILER,
                   ROLE_OPERATOR: COORDINATOR_CALLABLE_BY_OPERATOR}.get(caller.authrole)
        if allowed is None or procedure not in allowed:
            raise RpcError(ERR_DENIED, f"procedure not allowed for {caller.authrole}")
        if not isinstance(payload, Mapping):
            raise RpcError(ERR_INVALID, "payload must be an object")
        if procedure == PROC_OP_SET_BOARD_MAPPING and resolved is None:
            raise RpcError(ERR_INVALID, "set_board_mapping requires a resolved Device identity")
        c = self.coordinator
        svc: dict[str, Callable[[], Any]] = {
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
        return _map_errors(svc[procedure])

    def resolve_mapping(self, caller: SessionInfo, payload: Mapping[str, Any]) -> tuple[str, str, str]:
        """Operator set_board_mapping step 1 (runs OFF the writer thread: it reads the
        Device). Returns the identity from the allowlisted Device, never from payload."""
        if caller.authrole != ROLE_OPERATOR:
            raise RpcError(ERR_DENIED, "only the operator may change board mappings")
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


async def run_snapshot(rpc: CoordinatorRpc, caller: SessionInfo, payload: Any,
                       on_writer: Callable[[Callable[[], Any]], Any],
                       call_read_local: Callable[[str, dict[str, Any]], Any]) -> dict[str, Any]:
    """Spec §8.1 snapshot: authorize, call the source's read_local once with
    {resource_id, request_id} under a bounded timeout, validate freshness, and return
    {request_id, observation} or {request_id, error{code, message}}. Invalid or stale
    requests raise (no request_id to answer to); never creates a forwarding assignment."""
    try:
        _sc, req = await on_writer(lambda: rpc.authorize_snapshot(caller, payload))
    except SnapshotDeniedError:
        rid = payload.get("request_id") if isinstance(payload, Mapping) else None
        return wire.snapshot_error(str(rid), ERR_DENIED)
    try:
        reply = await asyncio.wait_for(
            call_read_local(agent_read_local_uri(req.source_domain),
                            wire.read_local_request(req.source_resource, req.correlation_id)),
            timeout=req.timeout_seconds)
    except asyncio.TimeoutError:
        return wire.snapshot_error(req.correlation_id, ERR_TIMEOUT)
    except Exception:  # noqa: BLE001 - source agent missing/failed: no detail disclosed
        return wire.snapshot_error(req.correlation_id, ERR_UNAVAILABLE)
    try:
        obs = wire.parse_read_local_reply(reply, request_id=req.correlation_id, domain_id=req.source_domain,
                                          resource_id=req.source_resource)
    except wire.WireError as exc:
        return wire.snapshot_error(req.correlation_id, exc.code if exc.code != ERR_INVALID else ERR_UNAVAILABLE)
    return wire.snapshot_ok(req.correlation_id, obs)


# --------------------------------------------------------------------------
# Network runner (host-mode tested against Crossbar 26.11.x).
# --------------------------------------------------------------------------
# Reconnect policy for the management services (coordinator, reconciler) towards the router.
# Retry forever, but cap the backoff: autobahn's default cap is 300 s, which after a slow cold
# boot or a router restart would leave the plane down for minutes. Reconnecting only re-runs
# the normal ticket login over the same transport; it grants nothing by itself (agents must
# re-register, see Coordinator), so authentication and fail-closed behaviour are unchanged.
RECONNECT_POLICY: dict[str, float] = {
    "max_retries": -1,
    "initial_retry_delay": 1.0,
    "retry_delay_growth": 1.5,
    "max_retry_delay": 5.0,
    "retry_delay_jitter": 0.1,
}


def build_transport(endpoint: str, *, ca_file: Optional[str] = None) -> dict[str, Any]:
    """Autobahn transport config for ``unix:/path`` (service socket, no TLS:
    the socket is local-only and protected by directory permissions) or
    ``wss://host:port/path`` (TLS verified against ``ca_file``, hostname on).
    Plain ``ws://`` over TCP is refused. Both carry :data:`RECONNECT_POLICY`."""
    import ssl

    if endpoint.startswith("unix:"):
        path = endpoint[len("unix:"):]
        if not path.startswith("/"):
            raise ValueError("unix transport needs an absolute path")
        return {"type": "websocket", "url": "ws://localhost/ws",
                "endpoint": {"type": "unix", "path": path}, **RECONNECT_POLICY}
    if endpoint.startswith("wss://"):
        if not ca_file:
            raise ValueError("wss transport requires ca_file (verification is never disabled)")
        tls = ssl.create_default_context(cafile=ca_file)  # CERT_REQUIRED + check_hostname
        return {"type": "websocket", "url": endpoint, "endpoint": {"tls": tls}, **RECONNECT_POLICY}
    raise ValueError("transport must be unix:/abs/path or wss://...")


def run(coordinator: Any, snapshots: Any, *, transport: Mapping[str, Any], realm: str, authid: str,
        ticket: str, principals: Optional[Mapping[str, Principal]] = None,
        tick_interval_s: float = 1.0, mapping_authority: Any = None,
        peer_endpoints: Optional[Mapping[str, tuple[str, int]]] = None) -> None:  # pragma: no cover - router
    from autobahn.asyncio.component import Component, run as ab_run  # type: ignore[import-not-found]
    from autobahn.wamp.exception import ApplicationError  # type: ignore[import-not-found]
    from autobahn.wamp.types import RegisterOptions  # type: ignore[import-not-found]

    principals = principals or default_principals()
    binder = CallerBinder(principals)
    rpc = CoordinatorRpc(coordinator, snapshots, mapping_authority,
                         peer_endpoints=dict(peer_endpoints or DEFAULT_PEER_ENDPOINTS))
    resolver = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdio-resolve")
    writer = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="sdio-writer")
    agent_domains = sorted({p.domain_id for p in principals.values() if p.role == ROLE_AGENT})
    ticker_started: list[Any] = []  # holds the single ticker task once started

    comp = Component(
        transports=[dict(transport)],
        realm=realm,
        authentication={"ticket": {"authid": authid, "ticket": ticket}},
    )

    async def on_writer(fn: Callable[[], Any]) -> Any:
        return await asyncio.get_running_loop().run_in_executor(writer, fn)

    def bind(details: Any) -> SessionInfo:
        return binder.bind(getattr(details, "caller_authid", None), getattr(details, "caller_authrole", None),
                           getattr(details, "caller", None))

    def wrap(proc: str, uri_domain: Optional[str] = None):
        async def handler(payload: Any = None, details: Any = None) -> Any:
            try:
                caller = bind(details)
                resolved = None
                if proc == PROC_OP_SET_BOARD_MAPPING:
                    resolved = await asyncio.get_running_loop().run_in_executor(
                        resolver, lambda: rpc.resolve_mapping(caller, payload or {}))
                return await on_writer(lambda: rpc.dispatch(proc, caller, payload if payload is not None else {},
                                                            resolved=resolved, uri_domain=uri_domain))
            except RpcError as exc:
                raise ApplicationError(exc.uri, exc.message)
        return handler

    @comp.on_join
    async def joined(session: Any, _details: Any) -> None:
        log.info("coordinator joined realm=%s as %s; registering procedures", realm, authid)
        opts = RegisterOptions(details_arg="details", match="exact")
        for domain in agent_domains:
            for op in AGENT_OPS:
                if op == PROC_REQUEST_SNAPSHOT:
                    continue
                await session.register(wrap(op, domain), domain_proc_uri(domain, op), options=opts)

            def make_snapshot(d: str):
                async def snapshot(payload: Any = None, details: Any = None) -> Any:
                    try:
                        caller = bind(details)
                        if caller.authrole != ROLE_AGENT or caller.domain_id != d:
                            raise RpcError(ERR_DENIED, "wrong domain: another domain's procedure")
                        return await run_snapshot(rpc, caller, payload, on_writer,
                                                  lambda uri, arg: session.call(uri, arg))
                    except RpcError as exc:
                        raise ApplicationError(exc.uri, exc.message)
                return snapshot
            await session.register(make_snapshot(domain), domain_proc_uri(domain, PROC_REQUEST_SNAPSHOT),
                                   options=opts)
        for proc in sorted(COORDINATOR_CALLABLE_BY_RECONCILER | COORDINATOR_CALLABLE_BY_OPERATOR):
            await session.register(wrap(proc), proc, options=opts)

        # One ticker per process. on_join runs again after every router reconnect; a second
        # ticker would double the tick rate. The ticker keeps running while disconnected so
        # leases still expire and routes are swept on schedule.
        if not ticker_started:
            async def ticker() -> None:
                while True:
                    try:
                        await on_writer(coordinator.tick)
                    except FailClosedError:
                        log.error("coordinator fail-closed; ticks stopped granting")
                    except Exception:  # noqa: BLE001
                        log.exception("tick failed")
                    await asyncio.sleep(tick_interval_s)
            ticker_started.append(asyncio.get_running_loop().create_task(ticker()))
            log.info("coordinator ready (contract sdio-spec-v1)")
        else:
            log.info("coordinator rejoined router; procedures registered again (contract sdio-spec-v1)")

    @comp.on_disconnect
    async def disconnected(*_args: Any, **_kw: Any) -> None:
        log.warning("coordinator lost the router connection; reconnecting (ticks continue, leases expire on schedule)")

    ab_run([comp], log_level="info")
