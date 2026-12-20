"""Local traffic controller timing policy and accepted-input cache.

The controller never talks to a peer broker. ``on_remote_input`` accepts an
already-mapped local route envelope; only the future DestinationMapper may
publish to that stable input boundary.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from ..common.clock import Clock
from ..common.models import (
    InputStatus,
    LightCommand,
    Observation,
    RouteEnvelope,
    parse_wire,
)
from ..common.topics import input_status, light_command, local_input, local_observation
from ..common.validation import validate_domain, validate_flow_uid, validate_identifier


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number")
    return number


class ControllerMode(StrEnum):
    LOCAL_ONLY = "LOCAL_ONLY"
    LOCAL_PLUS_REMOTE = "LOCAL_PLUS_REMOTE"


@dataclass(frozen=True, slots=True)
class TimingLimits:
    """Bounded controller timing parameters in seconds."""

    base_green_seconds: int = 10
    min_green_seconds: int = 5
    max_green_seconds: int = 20
    fixed_green_seconds: int | None = None
    remote_timeout_seconds: int = 5
    # Spec §7.4: a missing local sensor selects fixed timing.  A local reading
    # older than this (controller's monotonic reception clock) counts as missing.
    local_timeout_seconds: int = 5

    def __post_init__(self) -> None:
        base = _positive_int(self.base_green_seconds, "base_green_seconds")
        minimum = _positive_int(self.min_green_seconds, "min_green_seconds")
        maximum = _positive_int(self.max_green_seconds, "max_green_seconds")
        _positive_int(self.remote_timeout_seconds, "remote_timeout_seconds")
        _positive_int(self.local_timeout_seconds, "local_timeout_seconds")
        if not minimum <= base <= maximum:
            raise ValueError(
                "green durations must satisfy min_green_seconds <= "
                "base_green_seconds <= max_green_seconds"
            )
        if self.fixed_green_seconds is not None:
            fixed = _positive_int(self.fixed_green_seconds, "fixed_green_seconds")
            if not minimum <= fixed <= maximum:
                raise ValueError(
                    "fixed_green_seconds must be between min_green_seconds and "
                    "max_green_seconds"
                )

    @property
    def effective_fixed_green_seconds(self) -> int:
        if self.fixed_green_seconds is None:
            return self.base_green_seconds
        return self.fixed_green_seconds


@dataclass(frozen=True, slots=True)
class Decision:
    next_green_seconds: int
    mode: ControllerMode


class TimingPolicy:
    """Illustrative bounded next-green calculation for simulated counts."""

    def decide(
        self,
        local: Observation | None,
        remote: Observation | None,
        limits: TimingLimits,
    ) -> Decision:
        if not isinstance(limits, TimingLimits):
            raise TypeError("limits must be TimingLimits")
        if local is not None and not isinstance(local, Observation):
            raise TypeError("local must be an Observation or None")
        if remote is not None and not isinstance(remote, Observation):
            raise TypeError("remote must be an Observation or None")
        if local is None:
            return Decision(
                next_green_seconds=limits.effective_fixed_green_seconds,
                mode=ControllerMode.LOCAL_ONLY,
            )

        remote_count = 0 if remote is None else remote.vehicle_count
        mode = (
            ControllerMode.LOCAL_ONLY
            if remote is None
            else ControllerMode.LOCAL_PLUS_REMOTE
        )
        raw = (
            limits.base_green_seconds
            + local.vehicle_count // 5
            + remote_count // 5
        )
        bounded = max(
            limits.min_green_seconds,
            min(raw, limits.max_green_seconds),
        )
        return Decision(next_green_seconds=bounded, mode=mode)


class TrafficController:
    """Caches local and accepted remote readings and evaluates timing policy."""

    def __init__(
        self,
        *,
        domain_id: str,
        local_resource_id: str,
        remote_slot: str,
        clock: Clock,
        limits: TimingLimits | None = None,
        policy: TimingPolicy | None = None,
    ) -> None:
        self._domain_id = validate_domain(domain_id)
        self._local_resource_id = validate_identifier(
            local_resource_id, "local_resource_id"
        )
        self._remote_slot = validate_identifier(remote_slot, "remote_slot")
        if limits is not None and not isinstance(limits, TimingLimits):
            raise TypeError("limits must be TimingLimits")
        if policy is not None and not isinstance(policy, TimingPolicy):
            raise TypeError("policy must be a TimingPolicy")
        self._clock = clock
        self._limits = limits if limits is not None else TimingLimits()
        self._policy = policy if policy is not None else TimingPolicy()

        self._local_reading: Observation | None = None
        self._local_received_at: float | None = None
        self._remote_reading: Observation | None = None
        self._remote_flow_uid: str | None = None
        self._remote_revision: int | None = None
        self._remote_received_at: float | None = None

    @property
    def local_reading(self) -> Observation | None:
        return self._local_reading

    @property
    def remote_reading(self) -> Observation | None:
        return self._remote_reading

    @property
    def current_flow_uid(self) -> str | None:
        return self._remote_flow_uid

    @property
    def current_flow_revision(self) -> int | None:
        return self._remote_revision

    def on_local(self, observation: Observation) -> None:
        """Accept an observation from this controller's own local input."""

        if not isinstance(observation, Observation):
            raise TypeError("observation must be an Observation")
        if observation.domain_id != self._domain_id:
            raise ValueError("local observation domain does not match controller")
        if observation.resource_id != self._local_resource_id:
            raise ValueError("local observation resource does not match controller")
        self._local_reading = observation
        self._local_received_at = _finite_number(
            self._clock.monotonic(), "clock.monotonic()"
        )

    def on_remote_input(self, envelope: RouteEnvelope) -> None:
        """Accept a mapped envelope from the local stable input boundary.

        Source freshness and destination authorization are enforced before this
        boundary by the future DestinationMapper. The controller independently
        applies its monotonic reception timeout.
        """

        if not isinstance(envelope, RouteEnvelope):
            raise TypeError("envelope must be a RouteEnvelope")
        if envelope.target_domain != self._domain_id:
            raise ValueError("remote input target domain does not match controller")
        if envelope.target_slot != self._remote_slot:
            raise ValueError("remote input target slot does not match controller")
        received_at = _finite_number(self._clock.monotonic(), "clock.monotonic()")
        self._remote_reading = envelope.observation
        self._remote_flow_uid = envelope.flow_uid
        self._remote_revision = envelope.assignment_revision
        self._remote_received_at = received_at

    def on_revoke(self, uid: str, revision: int) -> None:
        """Clear cached remote input only when UID and revision match."""

        flow_uid = validate_flow_uid(uid)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be an integer >= 1")
        if self._remote_flow_uid == flow_uid and self._remote_revision == revision:
            self._clear_remote()

    def decide(self, now: float) -> Decision:
        """Evaluate the current decision using the monotonic reception timeout."""

        current = _finite_number(now, "now")
        if self._local_reading is not None and self._local_received_at is not None:
            if current < self._local_received_at:
                raise ValueError("now precedes local reception on the monotonic clock")
            if current - self._local_received_at >= self._limits.local_timeout_seconds:
                self._local_reading = None
                self._local_received_at = None
        remote: Observation | None = None
        if self._remote_reading is not None and self._remote_received_at is not None:
            if current < self._remote_received_at:
                raise ValueError("now precedes remote reception on the monotonic clock")
            elapsed = current - self._remote_received_at
            if elapsed >= self._limits.remote_timeout_seconds:
                self._clear_remote()
            else:
                remote = self._remote_reading
        return self._policy.decide(self._local_reading, remote, self._limits)

    def _clear_remote(self) -> None:
        self._remote_reading = None
        self._remote_flow_uid = None
        self._remote_revision = None
        self._remote_received_at = None


COMMAND_REFRESH_SECONDS = 5.0


class ControllerService:
    """Wires the controller to its local topics and commands its own light.

    Subscribes to the local observation, the stable upstream input and its
    status (spec §7.4).  Never subscribes to peer ingress and never commands
    another domain's light.  Re-sends the current request on change and every
    ``COMMAND_REFRESH_SECONDS`` so a restarted light recovers.
    """

    def __init__(
        self,
        *,
        controller: TrafficController,
        domain_id: str,
        local_resource_id: str,
        remote_slot: str,
        controller_id: str,
        light_id: str,
        bus,
        logger,
    ) -> None:
        self._controller = controller
        self._light_id = light_id
        self._bus = bus
        self._logger = logger
        self.observation_topic = local_observation(domain_id, local_resource_id)
        self.input_topic = local_input(domain_id, remote_slot, controller_id)
        self.status_topic = input_status(domain_id, remote_slot, controller_id)
        self.command_topic = light_command(domain_id, light_id)
        self._last_sent: Decision | None = None
        self._last_sent_at: float | None = None
        self._last_mode: ControllerMode | None = None
        self.rejected_inputs = 0

    async def start(self) -> None:
        await self._bus.subscribe(self.observation_topic, self.on_observation, qos=1)
        await self._bus.subscribe(self.input_topic, self.on_input, qos=1)
        await self._bus.subscribe(self.status_topic, self.on_status, qos=1)

    def _reject(self, kind: str, exc: Exception) -> None:
        self.rejected_inputs += 1
        self._logger.emit("input_rejected", level="WARNING", input=kind, reason=type(exc).__name__)

    def on_observation(self, topic: str, payload: bytes) -> None:
        try:
            self._controller.on_local(parse_wire(Observation, payload))
        except ValueError as exc:
            self._reject("local", exc)

    def on_input(self, topic: str, payload: bytes) -> None:
        try:
            envelope = parse_wire(RouteEnvelope, payload)
            self._controller.on_remote_input(envelope)
        except ValueError as exc:
            self._reject("remote", exc)
            return
        self._logger.emit(
            "local_input",
            flow_uid=envelope.flow_uid,
            revision=envelope.assignment_revision,
            resource_id=envelope.observation.resource_id,
            boot_id=str(envelope.observation.boot_id),
            sequence=envelope.observation.sequence,
        )

    def on_status(self, topic: str, payload: bytes) -> None:
        try:
            status = parse_wire(InputStatus, payload)
            self._controller.on_revoke(status.flow_uid, status.assignment_revision)
        except ValueError as exc:
            self._reject("status", exc)
            return
        self._logger.emit(
            "route_removed", flow_uid=status.flow_uid, revision=status.assignment_revision, reason=status.reason
        )

    def step(self, now: float) -> Decision:
        decision = self._controller.decide(now)
        if decision.mode is not self._last_mode:
            self._logger.emit(
                "controller_mode",
                mode=decision.mode.value,
                previous_mode=None if self._last_mode is None else self._last_mode.value,
                next_green_seconds=decision.next_green_seconds,
            )
            self._last_mode = decision.mode
        due = self._last_sent_at is None or now - self._last_sent_at >= COMMAND_REFRESH_SECONDS
        if decision != self._last_sent or due:
            command = LightCommand(
                light_id=self._light_id,
                next_green_seconds=decision.next_green_seconds,
                mode=decision.mode.value,
            )
            self._bus.publish(self.command_topic, command.model_dump_json().encode("utf-8"), qos=1, retain=False)
            if decision != self._last_sent:
                self._logger.emit(
                    "light_command",
                    next_green_seconds=decision.next_green_seconds,
                    mode=decision.mode.value,
                )
            self._last_sent = decision
            self._last_sent_at = now
        return decision


def main(argv: list[str] | None = None) -> int:
    """``python -m sdio_federated_iot.domain.traffic_controller --config ...`` (see domain/process.py)."""

    from .process import component_main

    return component_main("traffic_controller", argv)


if __name__ == "__main__":
    raise SystemExit(main())
