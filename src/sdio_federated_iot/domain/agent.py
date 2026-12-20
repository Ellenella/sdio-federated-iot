"""DomainAgent: one configuration-driven agent for both domains (no A/B fork).

All state is owned by one asyncio loop. A failed or late poll never changes
routes; leases expire independently of WAMP connectivity. A lost WAMP session
does not drop routes: they live until their lease ends or a new registration.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from .forwarder import (
    MAX_AGE_SECONDS,
    SCHEMA,
    Assignment,
    Clock,
    InvalidPayload,
    Observation,
    SourceForwarder,
    observation_topic,
)
from .mqtt_client import Message, MessagingPort
from .wamp_client import FederationError, FederationPort

CAPABILITY = "vehicle-count"


class DestinationPort(Protocol):
    """Adapter point for Windows A's DestinationMapper (signature to be agreed)."""

    async def install_destination(self, assignment: Assignment, *, deadline: float, session_id: str) -> bool: ...
    async def revoke(self, uid: str, revision: int) -> None: ...
    def route_health(self) -> list[dict]: ...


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
        destination: DestinationPort | None = None,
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
        self._grants: dict[tuple[str, str], _Grant] = {}
        self._retired: dict[tuple[str, str], int] = {}
        self._acks: dict[tuple[str, int, str, str], None] = {}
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
        topic = observation_topic(self.config.domain_id, self.config.sensor_id)
        await self._local.subscribe(topic, self.on_local_message)

    def on_local_message(self, message: Message) -> None:
        try:
            obs = Observation.parse(message.payload)
        except InvalidPayload:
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
        if self._clock.monotonic() - received > MAX_AGE_SECONDS or not obs.is_fresh(self._clock.utc_now()):
            return None
        return obs

    async def read_local(self, request: dict) -> dict:
        """RPC handler for the coordinator: cached sample only, never a stream."""
        resource = request.get("resource_id")
        if resource != self.config.sensor_id or not self.export_allowed(resource):
            raise FederationError("sdio.error.denied")
        obs = self._fresh_local()
        if obs is None:
            raise FederationError("sdio.error.unavailable")
        return {"request_id": request.get("request_id"), "observation": obs.to_wire()}

    # --- control plane -----------------------------------------------------
    async def register(self) -> None:
        epoch = self._epoch
        reply = await self._federation.register(
            {"agent_instance": self.config.agent_instance, "resources": self.config.resources}
        )
        session = reply.get("session_id")
        if epoch != self._epoch or not isinstance(session, str) or not session:
            raise FederationError("sdio.error.invalid", "unusable registration reply")
        interval = reply.get("poll_interval_seconds")
        if type(interval) in (int, float) and 0 < interval <= 10:
            self.poll_interval = float(interval)
        # A new session invalidates every route and ACK of the old one.
        for key in list(self._grants):
            await self._remove(key)
        self._grants.clear()
        self._retired.clear()
        self._acks.clear()
        self._epoch += 1
        self.session_id = session
        if self._forwarder:
            await self._forwarder.set_session(session)

    def session_lost(self) -> None:
        self._epoch += 1
        self.session_id = None

    def report_health(self) -> dict:
        now = self._clock.monotonic()
        age = None if self._latest is None else int((now - self._latest[1]) * 1000)
        routes = self._forwarder.route_health() if self._forwarder else []
        if self._destination:
            routes += self._destination.route_health()
        return {
            "sensor_health": [
                {
                    "resource_id": self.config.sensor_id,
                    "fresh": self._fresh_local() is not None,
                    "last_sample_age_ms": age,
                    "export": self.export_allowed(self.config.sensor_id),
                }
            ],
            "route_health": routes,
        }

    async def poll(self) -> bool:
        """One poll in flight. True only if an authoritative reply was applied."""
        if self._polling or self.session_id is None:
            return False
        self._polling = True
        try:
            session, epoch = self.session_id, self._epoch
            started = self._clock.monotonic()  # leases count from request start
            try:
                reply = await self._federation.poll({"session_id": session, **self.report_health()})
            except FederationError as exc:  # NOT an empty assignment set
                if exc.code == "sdio.error.stale_session" and epoch == self._epoch:
                    self.session_lost()
                return False
            if epoch != self._epoch or reply.get("session_id") != session:
                return False  # stale in-flight response
            if not isinstance(reply.get("assignments"), list):
                return False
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
        wanted: dict[tuple[str, str], Assignment] = {}
        for raw in response["assignments"]:
            try:
                a = Assignment.from_wire(raw)
            except InvalidPayload:
                self.invalid_assignments += 1
                continue
            own = a.source_domain if a.role == "source" else a.target_domain
            if own != self.config.domain_id:
                self.invalid_assignments += 1
                continue
            wanted[(a.uid, a.role)] = a

        for key, grant in list(self._grants.items()):
            new = wanted.get(key)
            if new is None or new.revision != grant.assignment.revision or grant.deadline <= self._clock.monotonic():
                await self._remove(key)

        for key, a in wanted.items():
            if epoch != self._epoch:
                return
            if a.revision <= self._retired.get(key, -1):
                continue  # recovery needs a new revision
            deadline = poll_started + a.lease_seconds
            if deadline <= self._clock.monotonic():
                await self._remove(key)
                continue
            grant = self._grants.get(key)
            if grant is not None:  # same revision: renew without resubscribing
                grant.deadline = deadline
                if a.role == "source" and self._forwarder and not self._forwarder.renew(a.uid, a.revision, deadline):
                    await self._remove(key)
                continue
            installed = await self._install(a, deadline, session)
            if not installed:
                continue  # no ACK; retried on the next poll
            if epoch != self._epoch or self._clock.monotonic() >= deadline:
                await self._uninstall(a)
                continue
            self._grants[key] = _Grant(a, deadline)
            self._acks[(a.uid, a.revision, a.role, "install")] = None

    async def _install(self, a: Assignment, deadline: float, session: str) -> bool:
        if a.role == "source" and self._forwarder:
            return await self._forwarder.install_source(a, deadline=deadline, session_id=session)
        if a.role == "destination" and self._destination:
            return await self._destination.install_destination(a, deadline=deadline, session_id=session)
        return False

    async def _uninstall(self, a: Assignment) -> None:
        if a.role == "source" and self._forwarder:
            await self._forwarder.remove(a.uid, a.revision)
        elif a.role == "destination" and self._destination:
            await self._destination.revoke(a.uid, a.revision)

    async def _remove(self, key: tuple[str, str]) -> None:
        grant = self._grants.pop(key, None)
        if grant is None:
            return
        a = grant.assignment
        self._retired[key] = max(a.revision, self._retired.get(key, -1))
        await self._uninstall(a)
        self._acks.pop((a.uid, a.revision, a.role, "install"), None)
        self._acks[(a.uid, a.revision, a.role, "remove")] = None

    async def flush_acks(self) -> None:
        for key in list(self._acks):
            if self.session_id is None:
                return
            uid, revision, role, operation = key
            try:
                await self._federation.ack(
                    {
                        "session_id": self.session_id,
                        "uid": uid,
                        "revision": revision,
                        "role": role,
                        "operation": operation,
                        "result": "ok",
                        "reason": None,
                    }
                )
            except FederationError as exc:
                if exc.code == "sdio.error.stale_session":
                    self.session_lost()
                    return
                if exc.code != "sdio.error.stale_revision":
                    continue  # retry later; ACKs are idempotent
            self._acks.pop(key, None)

    async def expire(self) -> None:
        now = self._clock.monotonic()
        for key, grant in list(self._grants.items()):
            if now >= grant.deadline:
                await self._remove(key)
        if self._forwarder:
            await self._forwarder.expire(now)

    async def get_snapshot(
        self, resource_id: str | None, *, source_domain: str, request_id: str
    ) -> Observation:
        """One-shot discover + read. Installs no route."""
        if self.session_id is None:
            raise FederationError("sdio.error.unavailable", "not registered")
        found = await self._federation.discover(
            {"session_id": self.session_id, "source_domain": source_domain, "capability": CAPABILITY, "schema": SCHEMA}
        )
        matches = [
            r["resource_id"]
            for r in found.get("resources", [])
            if r.get("domain_id") == source_domain
            and r.get("available") is True
            and resource_id in (None, r.get("resource_id"))
        ]
        if not matches:
            raise FederationError("sdio.error.unavailable", "no authorized resource")
        reply = await self._federation.snapshot(
            {
                "session_id": self.session_id,
                "source_domain": source_domain,
                "resource_id": matches[0],
                "request_id": request_id,
            }
        )
        if reply.get("request_id") != request_id:
            raise FederationError("sdio.error.invalid", "uncorrelated reply")
        try:
            obs = Observation.from_wire(reply.get("observation"))
        except InvalidPayload as exc:
            raise FederationError("sdio.error.invalid", str(exc)) from exc
        if obs.domain_id != source_domain or obs.resource_id != matches[0] or not obs.is_fresh(self._clock.utc_now()):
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
                    except FederationError:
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
