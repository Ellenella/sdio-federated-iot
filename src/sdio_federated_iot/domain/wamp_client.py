"""WAMP control-plane port and Autobahn asyncio adapter (Windows B).

The domain letter is fixed at construction from local configuration, so a caller
can never choose which domain identity it acts as. Autobahn is imported lazily.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol

RpcHandler = Callable[[dict], Awaitable[dict]]
log = logging.getLogger("sdio.wamp")
_DOMAINS = {"intersection-a": "a", "intersection-b": "b"}


class FederationError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code} {detail}".strip())
        self.code = code


class FederationPort(Protocol):
    async def register(self, request: dict) -> dict: ...
    async def poll(self, request: dict) -> dict: ...
    async def ack(self, request: dict) -> dict: ...
    async def discover(self, request: dict) -> dict: ...
    async def snapshot(self, request: dict) -> dict: ...


class Procedures:
    """Exact URIs from specification section 8 for one domain ({d} = a | b)."""

    def __init__(self, domain_id: str) -> None:
        d = _DOMAINS[domain_id]
        self.register = f"sdio.domain.{d}.register"
        self.poll = f"sdio.domain.{d}.poll"
        self.ack = f"sdio.domain.{d}.ack"
        self.discover = f"sdio.domain.{d}.discover"
        self.snapshot = f"sdio.domain.{d}.snapshot"
        self.read_local = f"sdio.agent.{d}.read_local"


def _endpoint(handler: RpcHandler) -> RpcHandler:
    """Send FederationError codes to the caller as WAMP error URIs."""

    async def call(request: dict) -> dict:
        try:
            return await handler(request)
        except FederationError as exc:
            try:
                from autobahn.wamp.exception import ApplicationError
            except ImportError:
                raise exc from None
            raise ApplicationError(exc.code) from None

    return call


def _authentication(settings: "WampSettings") -> dict:
    if settings.authmethod == "ticket":
        return {"ticket": {"authid": settings.authid, "ticket": settings.secret}}
    if settings.authmethod == "wampcra":
        return {"wampcra": {"authid": settings.authid, "secret": settings.secret}}
    raise FederationError("sdio.error.invalid", "unsupported WAMP authmethod")


@dataclass(frozen=True)
class WampSettings:
    url: str
    realm: str
    authid: str
    secret: str
    ca_path: str
    authmethod: str = "ticket"  # amendment A1; "wampcra" only for stub routers in tests

    def __repr__(self) -> str:  # never leak the secret into logs
        return f"WampSettings({self.url}, realm={self.realm!r}, authid={self.authid!r})"


class AutobahnWampClient:
    def __init__(self, domain_id: str, *, timeout: float = 2.0) -> None:
        self.procedures = Procedures(domain_id)
        self._timeout = timeout
        self._session: Any = None
        self._component: Any = None
        self._component_done: Any = None
        self._read_local: RpcHandler | None = None
        self.joined = asyncio.Event()
        self.on_session_lost: Callable[[], None] | None = None

    def set_read_local(self, handler: RpcHandler) -> None:
        self._read_local = handler

    async def connect(self, settings: WampSettings) -> None:
        """Start Autobahn with automatic reconnect and bounded backoff."""
        if not settings.url.startswith("wss://"):
            raise FederationError("sdio.error.invalid", "only authenticated wss:// is allowed")
        from autobahn.asyncio.component import Component

        context = ssl.create_default_context(cafile=settings.ca_path)  # verifies cert and hostname
        host, _, port = settings.url[len("wss://") :].split("/", 1)[0].partition(":")
        self._component = Component(
            transports=[
                {
                    "type": "websocket",
                    "url": settings.url,
                    "endpoint": {"type": "tcp", "host": host, "port": int(port or 443), "tls": context},
                    "max_retries": -1,
                    "initial_retry_delay": 1,
                    "max_retry_delay": 10,
                }
            ],
            realm=settings.realm,
            authentication=_authentication(settings),
        )

        @self._component.on_join
        async def joined(session: Any, details: Any) -> None:
            await self.attach(session)

        @self._component.on_leave
        async def left(session: Any, details: Any) -> None:
            self.detach()

        self._component_done = self._component.start(asyncio.get_running_loop())
        try:
            await asyncio.wait_for(self.joined.wait(), self._timeout * 5)
        except BaseException as exc:
            await self.close()  # a failed first join must not keep retrying
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise FederationError("sdio.error.unavailable", "could not join the WAMP realm") from exc

    async def attach(self, session: Any) -> None:
        """Bind a joined session (also the seam used by tests)."""
        if self._read_local is not None:
            await asyncio.wait_for(
                session.register(_endpoint(self._read_local), self.procedures.read_local), self._timeout
            )
        self._session = session
        self.joined.set()

    def detach(self) -> None:
        self._session = None
        self.joined.clear()
        if self.on_session_lost is not None:
            self.on_session_lost()

    async def close(self) -> None:
        if self._component is not None:
            await self._component.stop()
        self._session = None
        self.joined.clear()

    async def register(self, request: dict) -> dict:
        return await self._call(self.procedures.register, request)

    async def poll(self, request: dict) -> dict:
        return await self._call(self.procedures.poll, request)

    async def ack(self, request: dict) -> dict:
        return await self._call(self.procedures.ack, request)

    async def discover(self, request: dict) -> dict:
        return await self._call(self.procedures.discover, request)

    async def snapshot(self, request: dict) -> dict:
        return await self._call(self.procedures.snapshot, request)

    async def _call(self, uri: str, request: dict) -> dict:
        if self._session is None:
            raise FederationError("sdio.error.unavailable", "no WAMP session")
        try:
            result = await asyncio.wait_for(self._session.call(uri, request), self._timeout)
        except asyncio.TimeoutError as exc:
            log.warning("%s -> sdio.error.timeout", uri)
            raise FederationError("sdio.error.timeout") from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # autobahn ApplicationError carries the URI in .error
            code = getattr(exc, "error", "sdio.error.unavailable")
            log.warning("%s -> %s", uri, code)
            raise FederationError(code) from exc
        if result is None:
            return {}
        if not isinstance(result, dict):
            raise FederationError("sdio.error.invalid", "reply is not an object")
        return result
