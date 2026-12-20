"""DomainAgent: one configuration-driven agent for both domains (no A/B fork).

All state is owned by one asyncio loop. A failed or late poll never changes
routes; leases expire independently of WAMP connectivity. A lost WAMP session
does not drop routes: they live until their lease ends or a new registration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import ValidationError

from ..common.clock import Clock
from ..common.control import (
    MAX_AGE_MS,
    DiscoveryRequest,
    DiscoveryResponse,
    PollRequest,
    PollResponse,
    ReadLocalRequest,
    RegistrationRequest,
    RegistrationResponse,
    SensorHealth,
    SnapshotRequest,
    SnapshotResponse,
    SourceRouteHealth,
)
from ..common.models import Ack, AckResult, Assignment, Observation, Operation, Role, parse_wire
from ..common.topics import local_observation
from .destination import DestinationEndpoint
from .forwarder import MAX_AGE_SECONDS, SourceForwarder, is_fresh
from .mqtt_client import Message, MessagingPort
from .wamp_client import FederationError, FederationPort

log = logging.getLogger("sdio.agent")
CAPABILITY = "vehicle-count"
SCHEMA = "traffic.observation.v1"
_M = TypeVar("_M")


def _parse(model: type[_M], data: object) -> _M:
    """Strictly validate a WAMP dictionary against a shared wire model."""
    try:
        return model.model_validate_json(json.dumps(data))
    except (ValidationError, TypeError, ValueError, RecursionError) as exc:
        raise FederationError("sdio.error.invalid", f"not a valid {model.__name__}") from exc


def _wire(model) -> dict:
    return model.model_dump(mode="json", by_alias=True)


@dataclass
class AgentConfig:
    domain_id: str
    sensor_id: str
    resources: list[dict]  # approved inventory (specification section 8.1)
    agent_instance: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass
class _Grant:
    assignment: Assignment
    deadline: float


class DomainAgent:
    def __init__(
        self,
        config: AgentConfig,
        federation: FederationPort,
        local: MessagingPort,
        clock: Clock,
        *,
        forwarder: SourceForwarder | None = None,
        destination: DestinationEndpoint | None = None,
    ) -> None:
        self.config = config
        self._federation = federation
        self._local = local
        self._clock = clock
        self._forwarder = forwarder
        self._destination = destination
        self.session_id: str | None = None
        self.poll_interval = 1.0
        self._epoch = 0
        self._polling = False
        self._grants: dict[str, _Grant] = {}  # source routes, keyed by uid
        self._retired: dict[str, int] = {}
        self._acks: dict[tuple[str, int, str, str], dict] = {}
        self._acked: set[tuple[str, int, str, str]] = set()  # successful ACKs this session
        self._latest: tuple[Observation, float] | None = None
        self._revoked_exports: set[str] = set()
        self.invalid_assignments = 0

    # --- local data and export -------------------------------------------
    def export_allowed(self, resource_id: str) -> bool:
        return resource_id not in self._revoked_exports and any(
            r["id"] == resource_id and r.get("export") is True for r in self.config.resources
        )

    def revoke_export(self, resource_id: str) -> None:
        self._revoked_exports.add(resource_id)

    async def start_local(self) -> None:
        await self._local.connect()
        topic = local_observation(self.config.domain_id, self.config.sensor_id)
        await self._local.subscribe(topic, self.on_local_message)

    def on_local_message(self, message: Message) -> None:
        try:
            obs = parse_wire(Observation, message.payload)
        except ValueError:
            return
        if obs.domain_id != self.config.domain_id or obs.resource_id != self.config.sensor_id:
            return
        if self._latest and self._latest[0].boot_id == obs.boot_id and obs.sequence <= self._latest[0].sequence:
            return
        self._latest = (obs, self._clock.monotonic())

    def _fresh_local(self) -> Observation | None:
        if self._latest is None:
            return None
        obs, received = self._latest
        if self._clock.monotonic() - received > MAX_AGE_SECONDS or not is_fresh(obs, self._clock):
            return None
        return obs

    async def read_local(self, request: dict) -> dict:
        """RPC handler for the coordinator: cached sample only, never a stream."""
        req = _parse(ReadLocalRequest, request)
        if req.resource_id != self.config.sensor_id or not self.export_allowed(req.resource_id):
            raise FederationError("sdio.error.denied")
        obs = self._fresh_local()
        if obs is None:
            raise FederationError("sdio.error.unavailable")
        return SnapshotResponse(request_id=req.request_id, observation=obs).model_dump(mode="json", by_alias=True)

    # --- control plane -----------------------------------------------------
    async def register(self) -> None:
        epoch = self._epoch
        request = _parse(
            RegistrationRequest,
            {"agent_instance": self.config.agent_instance, "resources": self.config.resources},
        )
        reply = _parse(RegistrationResponse, await self._federation.register(
            request.model_dump(mode="json", by_alias=True, exclude_none=True)))
        if epoch != self._epoch:
            raise FederationError("sdio.error.invalid", "registration superseded")
        self.poll_interval = float(reply.poll_interval_seconds)
        session = str(reply.session_id)
        # A new session invalidates every source route and pending ACK of the old one.
        for uid in list(self._grants):
            await self._remove(uid)
        self._grants.clear()
        self._retired.clear()
        self._acks.clear()
        self._acked.clear()
        self._epoch += 1
        self.session_id = session
        log.info("register ok: session %s, poll every %ss", session[:8], reply.poll_interval_seconds)
        if self._forwarder:
            await self._forwarder.set_session(session)
        if self._destination:  # A's endpoint keeps a same-revision route dormant (contract C7)
            await self._destination.begin_session(reply.session_id)

    def session_lost(self) -> None:
        self._epoch += 1
        self.session_id = None

    def report_health(self) -> dict:
        now = self._clock.monotonic()
        age = None if self._latest is None else min(MAX_AGE_MS, max(0, int((now - self._latest[1]) * 1000)))
        sensor = SensorHealth(
            resource_id=self.config.sensor_id,
            fresh=self._fresh_local() is not None,
            last_sample_age_ms=age,
            export=self.export_allowed(self.config.sensor_id),
        )
        routes = [SourceRouteHealth(**r) for r in (self._forwarder.route_health() if self._forwarder else [])]
        if self._destination:
            routes += list(self._destination.route_health())
        return {"sensor_health": [_wire(sensor)], "route_health": [_wire(r) for r in routes]}

    async def poll(self) -> bool:
        """One poll in flight. True only if an authoritative reply was applied."""
        if self._polling or self.session_id is None:
            return False
        self._polling = True
        try:
            session, epoch = self.session_id, self._epoch
            started = self._clock.monotonic()  # leases count from request start
            request = {"session_id": session, **self.report_health()}
            _parse(PollRequest, request)  # never send something the contract rejects
            try:
                reply = await self._federation.poll(request)
            except FederationError as exc:  # NOT an empty assignment set
                log.warning("poll error %s (not an empty set; deadlines kept)", exc.code)
                if exc.code == "sdio.error.stale_session" and epoch == self._epoch:
                    self.session_lost()
                return False
            if epoch != self._epoch or reply.get("session_id") != session:
                log.warning("poll reply ignored: stale session or superseded")
                return False  # stale in-flight response
            if not isinstance(reply.get("assignments"), list):
                log.warning("poll reply ignored: no assignment list")
                return False
            log.info("poll ok: %d assignment(s) %s", len(reply["assignments"]),
                     [(a.get("role"), str(a.get("uid"))[:8], a.get("revision"), a.get("lease_seconds"))
                      for a in reply["assignments"] if isinstance(a, dict)])
            await self.apply_assignments(reply, poll_started=started)
            await self.flush_acks()
            return True
        finally:
            self._polling = False

    async def apply_assignments(self, response: dict, *, poll_started: float) -> None:
        """Apply a full authoritative assignment set."""
        if self.session_id is None or response.get("session_id") != self.session_id:
            return
        session, epoch = self.session_id, self._epoch
        wanted: dict[tuple[str, Role], Assignment] = {}
        for raw in response["assignments"]:
            try:
                a = _parse(Assignment, raw)
            except FederationError:
                self.invalid_assignments += 1
                continue
            own = a.source_domain if a.role is Role.SOURCE else a.target_domain
            if own != self.config.domain_id:
                self.invalid_assignments += 1
                continue
            wanted[(a.uid, a.role)] = a

        sources = {uid: a for (uid, role), a in wanted.items() if role is Role.SOURCE}
        for uid, grant in list(self._grants.items()):
            new = sources.get(uid)
            if new is None or new.revision != grant.assignment.revision or grant.deadline <= self._clock.monotonic():
                await self._remove(uid)

        for uid, a in sources.items():
            if epoch != self._epoch:
                return
            if a.revision <= self._retired.get(uid, -1):
                continue  # recovery needs a new revision
            deadline = poll_started + a.lease_seconds
            if deadline <= self._clock.monotonic():
                await self._remove(uid)
                continue
            grant = self._grants.get(uid)
            if grant is not None:  # same revision: renew without resubscribing
                grant.deadline = deadline
                if self._forwarder and not self._forwarder.renew(uid, a.revision, deadline):
                    await self._remove(uid)
                continue
            if not self._forwarder or not await self._forwarder.install_source(a, deadline=deadline, session_id=session):
                continue  # no ACK; retried on the next poll
            if epoch != self._epoch or self._clock.monotonic() >= deadline:
                await self._forwarder.remove(uid, a.revision)
                continue
            self._grants[uid] = _Grant(a, deadline)
            self._queue(self._source_ack(a, Operation.INSTALL))

        if self._destination and epoch == self._epoch:
            incoming = PollResponse(
                session_id=uuid.UUID(session),
                assignments=[a for (_, role), a in wanted.items() if role is Role.DESTINATION],
            )
            for ack in await self._destination.apply_poll(incoming, poll_started_monotonic=poll_started):
                self._queue(ack)

    def _source_ack(self, a: Assignment, operation: Operation) -> Ack:
        return Ack(session_id=uuid.UUID(self.session_id), uid=a.uid, revision=a.revision, role=Role.SOURCE,
                   operation=operation, result=AckResult.OK, reason=None)

    def _queue(self, ack: Ack) -> None:
        key = (ack.uid, ack.revision, ack.role.value, ack.operation.value)
        if ack.result is AckResult.OK and key in self._acked:
            return  # amendment A2: one successful ACK per revision; renewals need none
        self._acks[key] = _wire(ack)

    async def _remove(self, uid: str) -> None:
        grant = self._grants.pop(uid, None)
        if grant is None:
            return
        a = grant.assignment
        self._retired[uid] = max(a.revision, self._retired.get(uid, -1))
        if self._forwarder:
            await self._forwarder.remove(uid, a.revision)
        self._acks.pop((uid, a.revision, Role.SOURCE.value, Operation.INSTALL.value), None)
        if self.session_id is not None:
            self._queue(self._source_ack(a, Operation.REMOVE))

    async def flush_acks(self) -> None:
        for key in list(self._acks):
            if self.session_id is None:
                return
            ack = self._acks[key]
            try:
                await self._federation.ack(ack)
            except FederationError as exc:
                log.warning("ack %s %s r%s %s -> %s", ack["operation"], ack["role"], ack["revision"],
                            str(ack["uid"])[:8], exc.code)
                if exc.code == "sdio.error.stale_session":
                    self.session_lost()
                    return
                if exc.code != "sdio.error.stale_revision":
                    continue  # retry later; ACKs are idempotent
            else:
                log.info("ack %s %s r%s %s ok (%s)", ack["operation"], ack["role"], ack["revision"],
                         str(ack["uid"])[:8], ack["result"])
                if ack["result"] == AckResult.OK.value:
                    self._acked.add(key)
            self._acks.pop(key, None)

    async def expire(self) -> None:
        now = self._clock.monotonic()
        for uid, grant in list(self._grants.items()):
            if now >= grant.deadline:
                await self._remove(uid)
        if self._forwarder:
            await self._forwarder.expire(now)
        if self._destination:
            await self._destination.sweep_once()

    async def get_snapshot(
        self, resource_id: str | None, *, source_domain: str, request_id: str
    ) -> Observation:
        """One-shot discover + read. Installs no route."""
        if self.session_id is None:
            raise FederationError("sdio.error.unavailable", "not registered")
        query = _parse(DiscoveryRequest, {
            "session_id": self.session_id, "source_domain": source_domain, "capability": CAPABILITY, "schema": SCHEMA})
        found = _parse(DiscoveryResponse, await self._federation.discover(_wire(query)))
        matches = [
            r.resource_id
            for r in found.resources
            if r.domain_id == source_domain and r.available and resource_id in (None, r.resource_id)
        ]
        if not matches:
            raise FederationError("sdio.error.unavailable", "no authorized resource")
        query = _parse(SnapshotRequest, {
            "session_id": self.session_id, "source_domain": source_domain, "resource_id": matches[0],
            "request_id": request_id})
        reply = _parse(SnapshotResponse, await self._federation.snapshot(_wire(query)))
        if str(reply.request_id) != request_id:
            raise FederationError("sdio.error.invalid", "uncorrelated reply")
        if reply.error is not None:
            raise FederationError(reply.error.code.value)
        obs = reply.observation
        if obs.domain_id != source_domain or obs.resource_id != matches[0] or not is_fresh(obs, self._clock):
            raise FederationError("sdio.error.invalid", "wrong or stale observation")
        return obs

    # --- process loop ------------------------------------------------------
    async def run(self, stop: asyncio.Event, *, expiry_interval: float = 0.2) -> None:
        await self.start_local()

        async def expiry() -> None:
            while not stop.is_set():
                await self.expire()
                await asyncio.sleep(expiry_interval)

        timer = asyncio.create_task(expiry())
        backoff = 1.0
        try:
            while not stop.is_set():
                delay = self.poll_interval
                if self.session_id is None:
                    try:
                        await self.register()
                        backoff = 1.0
                    except FederationError as exc:
                        log.warning("register error %s; retry in %.0f s", exc.code, backoff)
                        delay, backoff = backoff, min(backoff * 2, 10.0)
                else:
                    await self.poll()
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except asyncio.TimeoutError:
                    pass
        finally:
            timer.cancel()
            if self._forwarder:
                await self._forwarder.set_session(None)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import logging
    import os

    from .mqtt_client import MqttError
    from .runtime import ConfigError, load_config, run_agent

    parser = argparse.ArgumentParser(prog="sdio_federated_iot.domain.agent")
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def serve() -> None:
        await run_agent(load_config(args.config), os.environ, asyncio.Event())

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        return 0
    except (ConfigError, MqttError) as exc:
        logging.getLogger("sdio").error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
