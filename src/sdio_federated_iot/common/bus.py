"""Narrow local message-bus port used by the edge services, plus an in-memory bus.

The real implementation is Windows B's MQTT adapter (``domain/mqtt_client.py``),
wrapped by a thin shim if its method names differ.  Contract the adapter must
meet (spec §7.1, §8.3):

* ``publish`` is non-blocking and called on the owning asyncio loop.  It
  raises ``UnavailableError`` when the client is not connected (no CONNACK) —
  PROVISIONAL, see contract review C2.
* ``subscribe`` returns only after SUBACK for that exact topic and raises
  ``UnavailableError`` if the broker refuses it (granted QoS 0x80).
* ``unsubscribe`` returns after UNSUBACK; no handler runs for that topic
  afterwards.
* Handlers run on the owning asyncio loop, never on a Paho network thread
  (the adapter hands messages over with ``loop.call_soon_threadsafe``).
* Topics are exact; the local application never subscribes with wildcards.

``InMemoryBus`` delivers synchronously in-process.  It is for unit tests and
the single-process dry run only: it has no broker, no ACLs, no QoS and no
network, and evidence produced with it is labelled accordingly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

MAX_LOCAL_PAYLOAD_BYTES = 8 * 1024

Handler = Callable[[str, bytes], None]


@runtime_checkable
class MessageBus(Protocol):
    def publish(
        self, topic: str, payload: bytes, *, qos: int = 1, retain: bool = False
    ) -> None: ...

    async def subscribe(self, topic: str, handler: Handler, *, qos: int = 1) -> None: ...

    async def unsubscribe(self, topic: str) -> None:
        """Remove every handler for ``topic``; returns after UNSUBACK."""
        ...


def _check_topic(topic: object) -> str:
    if not isinstance(topic, str) or not topic or any(c in topic for c in "+#\x00"):
        raise ValueError("topic must be a non-empty exact topic without wildcards")
    return topic


@dataclass(frozen=True, slots=True)
class BusMessage:
    topic: str
    payload: bytes
    qos: int
    retain: bool


class InMemoryBus:
    """Synchronous exact-topic bus for tests and the in-process dry run."""

    def __init__(self, *, record: bool = True, max_records: int = 100_000) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self._record = record
        self._max_records = max_records
        self.messages: list[BusMessage] = []

    def publish(
        self, topic: str, payload: bytes, *, qos: int = 1, retain: bool = False
    ) -> None:
        _check_topic(topic)
        if not isinstance(payload, (bytes, bytearray)):
            raise TypeError("payload must be bytes")
        if len(payload) > MAX_LOCAL_PAYLOAD_BYTES:
            raise ValueError("payload exceeds the 8 KiB prototype limit")
        if qos not in (0, 1, 2):
            raise ValueError("qos must be 0, 1 or 2")
        data = bytes(payload)
        if self._record and len(self.messages) < self._max_records:
            self.messages.append(BusMessage(topic, data, qos, retain))
        for handler in tuple(self._handlers.get(topic, ())):
            handler(topic, data)

    async def subscribe(self, topic: str, handler: Handler, *, qos: int = 1) -> None:
        _check_topic(topic)
        if not callable(handler):
            raise TypeError("handler must be callable")
        self._handlers[topic].append(handler)

    async def unsubscribe(self, topic: str) -> None:
        _check_topic(topic)
        self._handlers.pop(topic, None)

    def subscribed(self, topic: str) -> bool:
        return bool(self._handlers.get(topic))

    def on(self, topic: str) -> list[BusMessage]:
        return [m for m in self.messages if m.topic == topic]
