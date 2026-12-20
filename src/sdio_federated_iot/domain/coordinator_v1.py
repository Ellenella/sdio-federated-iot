"""FederationPort for Ubuntu's running coordinator (``provisional-ubuntu-v1``).

The shared ``DomainAgent`` speaks the specification's message shapes (section
8: session UUID, flat ``Assignment``, ``Ack`` with operation/result). Ubuntu's
coordinator serves a different but equivalent contract. This adapter
translates between them so the agent, forwarder and destination endpoint stay
unchanged. Recorded as a deviation from specification section 8.

Ubuntu's rules this adapter enforces (Ubuntu handoff section 6):

* Only ``outcome == "ok"`` is authoritative. ``not_registered`` makes the agent
  register again (raised as ``stale_session``); ``error``/``timeout`` keep all
  current local deadlines (raised as ``unavailable``).
* Every served install is ACKed with its ``offer_seq``; after each renewal the
  install is ACKed again with the new ``offer_seq`` (no resubscribe).
* Removals are ACKed with ``kind="removal"`` once the agent has applied the
  reply (the route is absent from the assignment set, so the agent removed it).
* The session identity is the authenticated WAMP session on the router; the
  agent's session UUID is local and only fences this adapter's own state.

The peer endpoint and topics never come from the coordinator: they are built
from trusted local configuration and the canonical topic builders.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from ..common.topics import local_observation, peer_ingress
from ..common.validation import OBSERVATION_SCHEMA
from .wamp_client import FederationError, Procedures

# Ubuntu's IOFlow examples name the observation schema "sdio.observation.v1";
# the edge contract calls the same payload "traffic.observation.v1".
SCHEMA_ALIASES = frozenset({OBSERVATION_SCHEMA, "sdio.observation.v1"})
KIND_TO_V1 = {"sensor": "sensor", "controller-input": "actuator-input"}
_ERRORS = {
    "sdio.error.stale": "sdio.error.stale_revision",
    "sdio.error.invalid_argument": "sdio.error.invalid",
    "sdio.error.not_authorized": "sdio.error.denied",
    "sdio.error.fail_closed": "sdio.error.unavailable",
}


class RawRpc(Protocol):
    async def call(self, uri: str, request: dict) -> Any: ...


Key = tuple[str, int, str]  # (flow uid, route revision, role)


class CoordinatorV1Port:
    """Implements ``FederationPort`` on top of a raw WAMP caller."""

    def __init__(
        self,
        rpc: RawRpc,
        domain_id: str,
        endpoints: Mapping[str, tuple[str, int]],
        *,
        poll_interval_seconds: int = 1,
        max_age_seconds: int = 5,
    ) -> None:
        self._rpc = rpc
        self.domain_id = domain_id
        self.procedures = Procedures(domain_id)
        self._endpoints = dict(endpoints)  # target domain -> trusted broker endpoint
        self._poll_interval = poll_interval_seconds
        self._max_age = max_age_seconds
        self.session_id: str | None = None
        self.invalid_assignments = 0
        self._reset()

    def _reset(self) -> None:
        self._offers: dict[Key, int] = {}  # latest offer_seq served per route
        self._installed: set[Key] = set()  # install ACKed at least once this session
        self._pending_removals: dict[Key, bool] = {}  # True once the agent saw the reply

    # --- helpers --------------------------------------------------------------
    async def _call(self, uri: str, payload: dict) -> Any:
        try:
            return await self._rpc.call(uri, payload)
        except FederationError as exc:
            raise FederationError(_ERRORS.get(exc.code, exc.code)) from exc

    def _check_session(self, request: Mapping[str, Any]) -> None:
        if self.session_id is None or str(request.get("session_id")) != self.session_id:
            raise FederationError("sdio.error.stale_session")

    async def _send_ack(self, key: Key, kind: str) -> None:
        uid, revision, role = key
        payload: dict[str, Any] = {"flow_uid": uid, "route_revision": revision, "role": role, "kind": kind}
        if kind == "install":
            payload["offer_seq"] = self._offers[key]
        await self._call(self.procedures.ack, payload)

    # --- FederationPort -------------------------------------------------------
    async def register(self, request: dict) -> dict:
        inventory = []
        for r in request.get("resources", []):
            kind = KIND_TO_V1.get(r.get("kind"), r.get("kind"))
            # A destination input is addressed by its slot (IOFlow destinationTarget).
            rid = (r.get("slot") or r["id"]) if r.get("kind") == "controller-input" else r["id"]
            inventory.append({
                "resource_id": rid,
                "kind": kind,
                "exportable": r.get("export") is True,
                "metadata": {"capability": r.get("capability"), "schema": r.get("schema")},
            })
        reply = await self._call(self.procedures.register, {"inventory": inventory})
        if not isinstance(reply, Mapping) or reply.get("ok") is not True:
            raise FederationError("sdio.error.invalid", "unusable registration reply")
        self._reset()
        self.session_id = str(uuid.uuid4())
        return {"session_id": self.session_id, "poll_interval_seconds": self._poll_interval}

    async def poll(self, request: dict) -> dict:
        self._check_session(request)
        # Removals listed in an earlier reply that the agent has applied but not
        # ACKed itself (it held no such route): the route is gone, ACK now.
        for key, seen in list(self._pending_removals.items()):
            if seen:
                try:
                    await self._send_ack(key, "removal")
                except FederationError as exc:
                    if exc.code == "sdio.error.stale_session":
                        raise
                    if exc.code != "sdio.error.stale_revision":
                        continue  # keep it and retry on the next poll
                self._pending_removals.pop(key, None)
                self._installed.discard(key)
        reply = await self._call(self.procedures.poll, {})
        if not isinstance(reply, Mapping):
            raise FederationError("sdio.error.invalid", "poll reply is not an object")
        outcome = reply.get("outcome")
        if outcome == "not_registered":
            self.session_id = None
            raise FederationError("sdio.error.stale_session", "coordinator: not registered")
        if outcome != "ok":
            raise FederationError("sdio.error.unavailable", f"non-authoritative poll: {outcome}")

        for raw in reply.get("removals") or []:
            try:
                key = (str(raw["flow_uid"]), int(raw["route_revision"]), str(raw["role"]))
            except (KeyError, TypeError, ValueError):
                continue
            if raw.get("domain_id", self.domain_id) == self.domain_id:
                self._pending_removals.setdefault(key, False)

        assignments, renewals = [], []
        for raw in reply.get("assignments") or []:
            translated = self._translate(raw)
            if translated is None:
                self.invalid_assignments += 1
                continue
            key = (translated["uid"], translated["revision"], translated["role"])
            self._offers[key] = int(raw.get("offer_seq", 0))
            self._pending_removals.pop(key, None)
            if key in self._installed:
                renewals.append(key)
            assignments.append(translated)

        # The agent applies this reply before its next call; mark removals seen.
        for key in self._pending_removals:
            self._pending_removals[key] = True
        # Re-ACK renewals of already-installed routes with the new offer_seq.
        for key in renewals:
            try:
                await self._send_ack(key, "install")
            except FederationError as exc:
                if exc.code == "sdio.error.stale_session":
                    raise
        return {"session_id": self.session_id, "assignments": assignments}

    def _translate(self, raw: Any) -> dict | None:
        """Ubuntu RouteAssignment -> specification Assignment (validated by the agent)."""
        try:
            role = str(raw["role"])
            source, target = str(raw["source_domain"]), str(raw["destination_domain"])
            if str(raw["domain_id"]) != self.domain_id or raw.get("schema") not in SCHEMA_ALIASES:
                return None
            if (role == "source" and source != self.domain_id) or (role == "destination" and target != self.domain_id):
                return None
            host, port = self._endpoints[target]
            uid, revision = str(raw["flow_uid"]), int(raw["route_revision"])
            return {
                "uid": uid,
                "generation": int(raw["flow_generation"]),
                "revision": revision,
                "role": role,
                "source_domain": source,
                "source_resource": str(raw["source_resource"]),
                "target_domain": target,
                "target_slot": str(raw["destination_target"]),
                "schema": OBSERVATION_SCHEMA,
                "source_topic": local_observation(source, str(raw["source_resource"])),
                "peer_endpoint": {"host": host, "port": port},
                "ingress_topic": peer_ingress(target, source, uid, revision),
                "max_age_seconds": self._max_age,
                "lease_seconds": int(raw["lease_seconds"]),
            }
        except (KeyError, TypeError, ValueError):
            return None

    async def ack(self, request: dict) -> dict:
        self._check_session(request)
        key = (str(request["uid"]), int(request["revision"]), str(request["role"]))
        operation = request.get("operation")
        if request.get("result", "ok") != "ok":
            return {}  # Ubuntu has no failure ACK; the route simply stays unacknowledged
        if operation == "install":
            if key not in self._offers:
                raise FederationError("sdio.error.stale_revision", "no offer for this route")
            await self._send_ack(key, "install")
            self._installed.add(key)
            return {}
        if operation == "remove":
            self._installed.discard(key)
            if key in self._pending_removals:
                await self._send_ack(key, "removal")
                self._pending_removals.pop(key, None)
            # A local removal (expiry, failed renewal) that the coordinator did not
            # request needs no ACK: Ubuntu only ACKs removals it listed.
            return {}
        raise FederationError("sdio.error.invalid", "unknown ACK operation")

    async def discover(self, request: dict) -> dict:
        self._check_session(request)
        reply = await self._call(self.procedures.discover, {})
        wanted = request.get("source_domain")
        resources = []
        for r in (reply or {}).get("resources", []) if isinstance(reply, Mapping) else []:
            if r.get("domain_id") != wanted or r.get("kind", "sensor") != "sensor":
                continue
            resources.append({
                "domain_id": r["domain_id"],
                "resource_id": r["resource_id"],
                "capability": request.get("capability"),
                "schema": OBSERVATION_SCHEMA,
                "available": True,  # disclosed only if exportable and authorized
            })
        return {"resources": resources}

    async def snapshot(self, request: dict) -> dict:
        self._check_session(request)
        correlation = str(request["request_id"])
        observation = await self._call(self.procedures.snapshot, {
            "source_domain": request["source_domain"],
            "source_resource": request["resource_id"],
            "correlation_id": correlation,
            "timeout_seconds": 2.0,
        })
        if not isinstance(observation, Mapping) or observation.get("correlation_id") != correlation:
            raise FederationError("sdio.error.invalid", "uncorrelated snapshot reply")
        obs = {k: v for k, v in observation.items() if k != "correlation_id"}
        return {"request_id": correlation, "observation": obs}

    # --- coordinator -> agent -----------------------------------------------------
    @staticmethod
    def wrap_read_local(handler: Callable[[dict], Awaitable[dict]]) -> Callable[[dict], Awaitable[dict]]:
        """Ubuntu calls read_local({resource_id, correlation_id}) and expects the
        observation itself with the correlation_id echoed."""

        async def read_local(request: dict) -> dict:
            correlation = str(request.get("correlation_id", ""))
            try:
                request_id = str(uuid.UUID(correlation))
            except ValueError:
                raise FederationError("sdio.error.invalid", "correlation_id must be a UUID") from None
            reply = await handler({"resource_id": request.get("resource_id"), "request_id": request_id})
            observation = reply.get("observation")
            if not isinstance(observation, Mapping):
                raise FederationError("sdio.error.unavailable")
            return {**observation, "correlation_id": correlation}

        return read_local
