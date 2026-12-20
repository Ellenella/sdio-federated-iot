"""One-shot snapshot over local MQTT (specification section 8.1).

The requester talks only to its local broker; the local agent does the WAMP
calls. A reply never activates a route or touches controller inputs.
The reply envelope is provisional and needs contract agreement.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import OrderedDict

from .agent import CAPABILITY, DomainAgent
from .forwarder import SCHEMA, InvalidPayload, Observation
from .mqtt_client import MAX_PAYLOAD_BYTES, Message, MessagingPort
from .wamp_client import FederationError

_REQUEST_FIELDS = {"request_id", "source_domain", "capability", "schema"}
_EXPIRY_SECONDS = 5


def request_topic(domain: str) -> str:
    return f"domains/{domain}/requests/snapshot"


def response_topic(domain: str, request_id: str) -> str:
    return f"domains/{domain}/responses/snapshot/{request_id}"


def _decode(payload: bytes) -> dict | None:
    if len(payload) > MAX_PAYLOAD_BYTES:
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _is_uuid(value: object) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


class SnapshotResponder:
    """Runs beside the agent and answers authorized local requests once."""

    def __init__(self, agent: DomainAgent, local: MessagingPort, *, max_pending: int = 4, window: int = 128) -> None:
        self._agent = agent
        self._local = local
        self._max_pending = max_pending
        self._window = window
        self._seen: OrderedDict[str, None] = OrderedDict()
        self.tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        await self._local.subscribe(request_topic(self._agent.config.domain_id), self.on_request)

    def on_request(self, message: Message) -> None:
        data = _decode(message.payload)
        if (
            data is None
            or set(data) != _REQUEST_FIELDS
            or not _is_uuid(data["request_id"])
            or data["capability"] != CAPABILITY
            or data["schema"] != SCHEMA
            or not isinstance(data["source_domain"], str)
            or data["request_id"] in self._seen
            or len(self.tasks) >= self._max_pending
        ):
            return
        self._seen[data["request_id"]] = None
        while len(self._seen) > self._window:
            self._seen.popitem(last=False)
        task = asyncio.get_running_loop().create_task(self._answer(data["request_id"], data["source_domain"]))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _answer(self, request_id: str, source_domain: str) -> None:
        try:
            obs = await self._agent.get_snapshot(None, source_domain=source_domain, request_id=request_id)
            reply = {"request_id": request_id, "observation": obs.to_wire()}
        except FederationError as exc:
            reply = {"request_id": request_id, "error": exc.code}
        topic = response_topic(self._agent.config.domain_id, request_id)
        self._local.publish(topic, json.dumps(reply).encode(), _EXPIRY_SECONDS)


class SnapshotRequester:
    def __init__(self, domain_id: str, local: MessagingPort, *, timeout: float = 6.0) -> None:
        self._domain = domain_id
        self._local = local
        self._timeout = timeout

    async def request(self, source_domain: str) -> Observation:
        request_id = str(uuid.uuid4())
        future: asyncio.Future[dict] = asyncio.get_running_loop().create_future()

        def on_reply(message: Message) -> None:
            data = _decode(message.payload)
            if data is not None and data.get("request_id") == request_id and not future.done():
                future.set_result(data)

        topic = response_topic(self._domain, request_id)
        await self._local.connect()
        await self._local.subscribe(topic, on_reply)  # SUBACK before publishing
        try:
            body = {"request_id": request_id, "source_domain": source_domain, "capability": CAPABILITY, "schema": SCHEMA}
            if not self._local.publish(request_topic(self._domain), json.dumps(body).encode(), _EXPIRY_SECONDS):
                raise FederationError("sdio.error.unavailable", "local broker")
            try:
                reply = await asyncio.wait_for(future, self._timeout)
            except asyncio.TimeoutError as exc:
                raise FederationError("sdio.error.timeout") from exc
        finally:
            await self._local.unsubscribe(topic, on_reply)
        if "error" in reply:
            raise FederationError(str(reply["error"]))
        try:
            obs = Observation.from_wire(reply.get("observation"))
        except InvalidPayload as exc:
            raise FederationError("sdio.error.invalid", str(exc)) from exc
        if obs.domain_id != source_domain:
            raise FederationError("sdio.error.invalid", "wrong source")
        return obs


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os
    import sys

    from .mqtt_client import MqttError, PahoMqttClient
    from .runtime import ConfigError, load_config, local_settings

    parser = argparse.ArgumentParser(prog="sdio_federated_iot.domain.request")
    parser.add_argument("--config", required=True)
    parser.add_argument("--source", required=True, help="source domain, e.g. intersection-a")
    args = parser.parse_args(argv)

    async def once() -> dict:
        cfg = load_config(args.config)
        domain = cfg["domain_id"]
        client_id = f"requester-{domain[-1]}-{os.getpid()}"
        local = PahoMqttClient(local_settings(cfg, os.environ, "requester", client_id))
        try:
            return (await SnapshotRequester(domain, local).request(args.source)).to_wire()
        finally:
            await local.close()

    try:
        print(json.dumps(asyncio.run(once())))
    except (ConfigError, MqttError, FederationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
