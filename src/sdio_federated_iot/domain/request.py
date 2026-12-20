"""One-shot snapshot over local MQTT (specification section 8.1).

The requester talks only to its local broker; the local agent does the WAMP
calls. A reply never activates a route or touches controller inputs.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import OrderedDict

from ..common.control import ErrorBody, LocalSnapshotRequest, SnapshotResponse
from ..common.errors import ErrorCode
from ..common.models import Observation, parse_wire
from ..common.topics import snapshot_request, snapshot_response
from .agent import CAPABILITY, SCHEMA, DomainAgent
from .mqtt_client import Message, MessagingPort
from .wamp_client import FederationError

_EXPIRY_SECONDS = 5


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
        await self._local.subscribe(snapshot_request(self._agent.config.domain_id), self.on_request)

    def on_request(self, message: Message) -> None:
        try:
            request = parse_wire(LocalSnapshotRequest, message.payload)
        except ValueError:
            return
        request_id = str(request.request_id)
        if request_id in self._seen or len(self.tasks) >= self._max_pending:
            return
        self._seen[request_id] = None
        while len(self._seen) > self._window:
            self._seen.popitem(last=False)
        task = asyncio.get_running_loop().create_task(self._answer(request.request_id, request.source_domain))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _answer(self, request_id: uuid.UUID, source_domain: str) -> None:
        try:
            obs = await self._agent.get_snapshot(None, source_domain=source_domain, request_id=str(request_id))
            reply = SnapshotResponse(request_id=request_id, observation=obs)
        except FederationError as exc:
            code = ErrorCode(exc.code) if exc.code in {c.value for c in ErrorCode} else ErrorCode.UNAVAILABLE
            reply = SnapshotResponse(request_id=request_id, error=ErrorBody(code=code))
        topic = snapshot_response(self._agent.config.domain_id, str(request_id))
        self._local.publish(topic, reply.model_dump_json(by_alias=True).encode(), _EXPIRY_SECONDS)


class SnapshotRequester:
    def __init__(self, domain_id: str, local: MessagingPort, *, timeout: float = 6.0) -> None:
        self._domain = domain_id
        self._local = local
        self._timeout = timeout

    async def request(self, source_domain: str) -> Observation:
        request_id = str(uuid.uuid4())
        future: asyncio.Future[SnapshotResponse] = asyncio.get_running_loop().create_future()

        def on_reply(message: Message) -> None:
            try:
                reply = parse_wire(SnapshotResponse, message.payload)
            except ValueError:
                return
            if str(reply.request_id) == request_id and not future.done():
                future.set_result(reply)

        topic = snapshot_response(self._domain, request_id)
        await self._local.connect()
        await self._local.subscribe(topic, on_reply)  # SUBACK before publishing
        try:
            body = LocalSnapshotRequest.model_validate_json(json.dumps(
                {"request_id": request_id, "source_domain": source_domain, "capability": CAPABILITY, "schema": SCHEMA}))
            payload = body.model_dump_json(by_alias=True).encode()
            if not self._local.publish(snapshot_request(self._domain), payload, _EXPIRY_SECONDS):
                raise FederationError("sdio.error.unavailable", "local broker")
            try:
                reply = await asyncio.wait_for(future, self._timeout)
            except asyncio.TimeoutError as exc:
                raise FederationError("sdio.error.timeout") from exc
        finally:
            await self._local.unsubscribe(topic, on_reply)
        if reply.error is not None:
            raise FederationError(reply.error.code.value)
        if reply.observation.domain_id != source_domain:
            raise FederationError("sdio.error.invalid", "wrong source")
        return reply.observation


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
        domain = cfg.domain_id
        client_id = f"requester-{domain[-1]}-{os.getpid()}"
        local = PahoMqttClient(local_settings(cfg, os.environ, "requester", client_id))
        try:
            return (await SnapshotRequester(domain, local).request(args.source)).model_dump(mode="json", by_alias=True)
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
