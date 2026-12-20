"""MQTT port and Paho 2.x adapter (Windows B).

Paho is imported lazily so domain logic and tests run without it. Network-thread
callbacks only hand immutable events to the asyncio loop; no state is mutated on
the Paho thread.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol, Union

from ..common.errors import UnavailableError

MAX_PAYLOAD_BYTES = 8 * 1024

# Connection events only: never passwords, topics or payloads.
log = logging.getLogger("sdio.mqtt")


@dataclass(frozen=True)
class Message:
    topic: str
    payload: bytes


Handler = Callable[[Message], Union[None, Awaitable[None]]]


class MqttError(Exception):
    pass


class MessagingPort(Protocol):
    async def connect(self) -> None: ...
    async def subscribe(self, topic: str, handler: Handler) -> None:
        """Return only after the broker acknowledged the subscription."""

    async def unsubscribe(self, topic: str, handler: Handler) -> None: ...
    def publish(self, topic: str, payload: bytes, expiry_seconds: int) -> bool:
        """Non-blocking QoS 1, never retained. False if not accepted."""

    def is_connected(self) -> bool: ...
    async def close(self) -> None: ...


@dataclass(frozen=True)
class MqttSettings:
    host: str
    port: int
    client_id: str
    username: str | None = None
    password: str | None = None  # resolved at startup from a credential reference
    ca_path: str | None = None  # set => TLS with certificate and hostname checks

    def __repr__(self) -> str:  # never leak the password into logs
        return f"MqttSettings({self.host}:{self.port}, client_id={self.client_id!r}, tls={bool(self.ca_path)})"


def _default_client_factory(client_id: str) -> Any:
    import paho.mqtt.client as mqtt

    return mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
        protocol=mqtt.MQTTv5,
    )


def _default_properties(expiry_seconds: int) -> Any:
    from paho.mqtt.packettypes import PacketTypes
    from paho.mqtt.properties import Properties

    properties = Properties(PacketTypes.PUBLISH)
    properties.MessageExpiryInterval = expiry_seconds
    return properties


class PahoMqttClient:
    """One instance per connection (local Broker B, or peer Broker A)."""

    def __init__(
        self,
        settings: MqttSettings,
        *,
        client_factory: Callable[[str], Any] = _default_client_factory,
        properties_factory: Callable[[int], Any] = _default_properties,
        queue_size: int = 100,
        timeout: float = 5.0,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory
        self._properties_factory = properties_factory
        self._queue_size = queue_size
        self._timeout = timeout
        self._client: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._connected = False
        self._connack: asyncio.Future[None] | None = None
        self._subacks: dict[int, asyncio.Future[Any]] = {}
        self._handlers: dict[str, list[Handler]] = {}
        self._queue: asyncio.Queue[Message] | None = None
        self._consumer: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.dropped = 0
        self.handler_errors = 0

    def is_connected(self) -> bool:
        return self._connected

    def _label(self) -> str:
        s = self._settings
        return f"{s.host}:{s.port} ({s.client_id})"

    async def connect(self) -> None:
        async with self._lock:
            if self._client is not None:
                if self._connected:
                    return
                raise MqttError("not connected; reconnect in progress")
            self._loop = asyncio.get_running_loop()
            self._queue = asyncio.Queue(self._queue_size)
            self._connack = self._loop.create_future()
            client = self._client_factory(self._settings.client_id)
            client.on_connect = self._on_connect
            client.on_connect_fail = self._on_connect_fail
            client.on_disconnect = self._on_disconnect
            client.on_subscribe = self._on_subscribe
            client.on_message = self._on_message
            if self._settings.username is not None:
                client.username_pw_set(self._settings.username, self._settings.password)
            if self._settings.ca_path is not None:
                client.tls_set(ca_certs=self._settings.ca_path)
            client.max_queued_messages_set(self._queue_size)
            client.reconnect_delay_set(min_delay=1, max_delay=8)  # Paho's default grows to 120 s
            self._client = client
            self._consumer = self._loop.create_task(self._consume())
            try:
                client.connect_async(self._settings.host, self._settings.port, keepalive=30, clean_start=True)
                client.loop_start()
                await asyncio.wait_for(self._connack, self._timeout)
            except BaseException as exc:
                await self._shutdown()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                log.warning("connect failed %s: %s", self._label(), type(exc).__name__)
                raise MqttError(f"connect failed: {type(exc).__name__}: {exc}") from exc

    async def subscribe(self, topic: str, handler: Handler) -> None:
        async with self._lock:
            if topic in self._handlers:  # reference-counted per topic
                self._handlers[topic].append(handler)
                return
            if not self._connected:
                raise MqttError("not connected")
            result, mid = self._client.subscribe(topic, qos=1)
            if result != 0:
                raise MqttError(f"subscribe rejected locally: {result}")
            future = self._loop.create_future()
            self._subacks[mid] = future
            try:
                codes = await asyncio.wait_for(future, self._timeout)
            except asyncio.TimeoutError as exc:
                self._client.unsubscribe(topic)
                raise MqttError("SUBACK timeout") from exc
            finally:
                self._subacks.pop(mid, None)
            if any(code.is_failure for code in codes):
                raise MqttError("subscription denied by broker")
            self._handlers[topic] = [handler]

    async def unsubscribe(self, topic: str, handler: Handler) -> None:
        async with self._lock:
            handlers = self._handlers.get(topic)
            if not handlers or handler not in handlers:
                return
            handlers.remove(handler)
            if not handlers:
                del self._handlers[topic]
                if self._connected:
                    self._client.unsubscribe(topic)

    def publish(self, topic: str, payload: bytes, expiry_seconds: int) -> bool:
        # Refuse while disconnected so Paho never builds a stale backlog.
        if not self._connected or len(payload) > MAX_PAYLOAD_BYTES:
            return False
        info = self._client.publish(
            topic, payload, qos=1, retain=False, properties=self._properties_factory(expiry_seconds)
        )
        return info.rc == 0

    async def close(self) -> None:
        async with self._lock:
            await self._shutdown()

    async def _shutdown(self) -> None:
        client, self._client = self._client, None
        if client is not None and self._connected:
            log.info("closing connection %s (requested by this process)", self._label())
        self._connected = False
        self._handlers.clear()
        if self._consumer is not None:
            self._consumer.cancel()
            self._consumer = None
        if client is not None:
            client.disconnect()
            await asyncio.to_thread(client.loop_stop)

    # --- Paho network thread: marshal only ---------------------------------
    def _post(self, fn: Callable[..., None], *args: Any) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(fn, *args)

    def _on_connect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        self._post(self._handle_connect, reason_code)

    def _on_disconnect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        self._post(self._handle_disconnect, client, reason_code)

    def _on_connect_fail(self, client: Any, userdata: Any) -> None:
        self._post(self._handle_connect_fail, client)

    def _on_subscribe(self, client: Any, userdata: Any, mid: int, codes: Any, properties: Any = None) -> None:
        self._post(self._handle_suback, mid, tuple(codes))

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        self._post(self._enqueue, Message(message.topic, bytes(message.payload)))

    # --- asyncio loop --------------------------------------------------------
    def _handle_connect(self, reason_code: Any) -> None:
        if self._client is None:
            return
        first = self._connack is not None and not self._connack.done()
        if reason_code.is_failure:
            log.warning("connection refused %s: %s", self._label(), reason_code)
            if first:
                self._connack.set_exception(MqttError(f"CONNACK refused: {reason_code}"))
            return
        self._connected = True
        if first:
            log.info("connected %s", self._label())
            self._connack.set_result(None)
        else:  # clean session after reconnect: restore subscriptions
            log.info("reconnected %s, restoring %d subscription(s)", self._label(), len(self._handlers))
            for topic in self._handlers:
                self._client.subscribe(topic, qos=1)

    def _handle_connect_fail(self, client: Any) -> None:
        if client is self._client:  # network or TLS failure; Paho keeps retrying
            log.warning("connect attempt failed %s", self._label())

    def _handle_disconnect(self, client: Any, reason_code: Any) -> None:
        if client is self._client and self._connected:  # not one we asked for
            log.warning("disconnected %s: %s", self._label(), reason_code)
        self._connected = False
        for future in self._subacks.values():
            if not future.done():
                future.set_exception(MqttError("disconnected"))

    def _handle_suback(self, mid: int, codes: tuple[Any, ...]) -> None:
        future = self._subacks.get(mid)
        if future is not None and not future.done():
            future.set_result(codes)

    def _enqueue(self, message: Message) -> None:
        if self._queue is None or len(message.payload) > MAX_PAYLOAD_BYTES:
            self.dropped += 1
            return
        if self._queue.full():  # drop the oldest observation
            self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(message)

    async def _consume(self) -> None:
        while True:
            message = await self._queue.get()
            for handler in list(self._handlers.get(message.topic, ())):
                try:
                    result = handler(message)
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # one bad message must not stop delivery
                    self.handler_errors += 1


class LocalBus:
    """Windows A's ``common.bus.MessageBus`` over one PahoMqttClient."""

    def __init__(self, client: MessagingPort, *, expiry_seconds: int = 5) -> None:
        self._client = client
        self._expiry = expiry_seconds
        self._handlers: dict[str, list[Handler]] = {}

    def publish(self, topic: str, payload: bytes, *, qos: int = 1, retain: bool = False) -> None:
        if retain or qos != 1:
            raise ValueError("this adapter publishes QoS 1, never retained")
        if not self._client.publish(topic, bytes(payload), self._expiry):
            raise UnavailableError("local broker not connected or publish refused")

    async def subscribe(self, topic: str, handler: Callable[[str, bytes], None], *, qos: int = 1) -> None:
        def deliver(message: Message) -> None:
            handler(message.topic, message.payload)

        try:
            await self._client.subscribe(topic, deliver)
        except MqttError as exc:
            raise UnavailableError(f"subscribe failed: {exc}") from exc
        self._handlers.setdefault(topic, []).append(deliver)

    async def unsubscribe(self, topic: str) -> None:
        for deliver in self._handlers.pop(topic, []):
            await self._client.unsubscribe(topic, deliver)

    async def close(self) -> None:
        await self._client.close()


async def connect_local_bus(*, host: str, port: int, client_id: str, username: str, password: str) -> LocalBus:
    """The seam Windows A's ``domain/process.py`` calls; returns after CONNACK."""

    client = PahoMqttClient(MqttSettings(host, port, client_id, username=username, password=password))
    await client.connect()
    return LocalBus(client)
