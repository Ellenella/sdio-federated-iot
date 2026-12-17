"""Unit tests for controller decisions, remote timeout, and revocation."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID
from math import nan

import pytest

from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.models import Observation, RouteEnvelope
from sdio_federated_iot.domain.sensor import build_observation
from sdio_federated_iot.domain.traffic_controller import (
    ControllerMode,
    Decision,
    TimingLimits,
    TimingPolicy,
    TrafficController,
)

BOOT_ID = UUID("b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
OTHER_BOOT_ID = UUID("d7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
FLOW_UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"
WHEN = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)


def observation(
    domain_id: str = "intersection-a",
    resource_id: str = "sensor-a",
    count: int = 10,
    boot_id: UUID = BOOT_ID,
) -> Observation:
    return build_observation(
        domain_id=domain_id,
        resource_id=resource_id,
        boot_id=boot_id,
        sequence=1,
        observed_at=WHEN,
        vehicle_count=count,
    )


def envelope(
    count: int = 25,
    *,
    target_domain: str = "intersection-a",
    target_slot: str = "upstream-traffic",
    uid: str = FLOW_UID,
    revision: int = 1,
) -> RouteEnvelope:
    return RouteEnvelope(
        flow_uid=uid,
        assignment_revision=revision,
        target_domain=target_domain,
        target_slot=target_slot,
        observation=observation(
            "intersection-b", "sensor-b", count, OTHER_BOOT_ID
        ),
    )


def controller(limits: TimingLimits | None = None) -> tuple[TrafficController, FakeClock]:
    clock = FakeClock(monotonic=0.0)
    return (
        TrafficController(
            domain_id="intersection-a",
            local_resource_id="sensor-a",
            remote_slot="upstream-traffic",
            clock=clock,
            limits=limits,
        ),
        clock,
    )


def test_local_only_baseline_count_10_requests_12_seconds() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    assert ctrl.decide(clock.monotonic()) == Decision(
        next_green_seconds=12,
        mode=ControllerMode.LOCAL_ONLY,
    )


def test_fresh_remote_count_25_with_local_10_requests_17_seconds() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    ctrl.on_remote_input(envelope(count=25))
    assert ctrl.decide(clock.monotonic()) == Decision(
        next_green_seconds=17,
        mode=ControllerMode.LOCAL_PLUS_REMOTE,
    )
    assert ctrl.current_flow_uid == FLOW_UID
    assert ctrl.current_flow_revision == 1
    assert ctrl.remote_reading is not None
    assert ctrl.remote_reading.vehicle_count == 25


def test_upper_bound_is_clamped_to_max_green() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=100))
    ctrl.on_remote_input(envelope(count=100))
    decision = ctrl.decide(clock.monotonic())
    assert decision == Decision(20, ControllerMode.LOCAL_PLUS_REMOTE)


def test_remote_timeout_expires_on_monotonic_deadline() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    ctrl.on_remote_input(envelope(count=25))

    clock.advance(4.999)
    ctrl.on_local(observation(count=10))  # the 1 Hz local sensor keeps publishing
    assert ctrl.decide(clock.monotonic()) == Decision(17, ControllerMode.LOCAL_PLUS_REMOTE)

    clock.advance(0.001)
    assert ctrl.decide(clock.monotonic()) == Decision(12, ControllerMode.LOCAL_ONLY)
    assert ctrl.remote_reading is None
    assert ctrl.current_flow_uid is None
    assert ctrl.current_flow_revision is None


def test_fresh_remote_reception_restarts_timeout() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    ctrl.on_remote_input(envelope(count=25))
    clock.advance(4.0)
    ctrl.on_remote_input(envelope(count=30))
    clock.advance(1.5)
    ctrl.on_local(observation(count=10))  # the 1 Hz local sensor keeps publishing
    assert ctrl.decide(clock.monotonic()) == Decision(18, ControllerMode.LOCAL_PLUS_REMOTE)
    clock.advance(3.5 - 1e-9)
    assert ctrl.decide(clock.monotonic()).next_green_seconds == 18
    clock.advance(1e-9)
    assert ctrl.decide(clock.monotonic()) == Decision(12, ControllerMode.LOCAL_ONLY)


def test_missing_local_sensor_uses_fixed_timing_even_with_remote() -> None:
    limits = TimingLimits(fixed_green_seconds=8)
    ctrl, clock = controller(limits)
    ctrl.on_remote_input(envelope(count=25))
    assert ctrl.decide(clock.monotonic()) == Decision(8, ControllerMode.LOCAL_ONLY)


def test_fixed_timing_defaults_to_base_green() -> None:
    ctrl, clock = controller(TimingLimits())
    assert ctrl.decide(clock.monotonic()) == Decision(10, ControllerMode.LOCAL_ONLY)


def test_local_update_and_remote_absence_recompute_decision() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    assert ctrl.decide(clock.monotonic()) == Decision(12, ControllerMode.LOCAL_ONLY)
    ctrl.on_local(observation(count=25))
    assert ctrl.decide(clock.monotonic()) == Decision(15, ControllerMode.LOCAL_ONLY)


def test_matching_revoke_clears_remote_and_returns_to_local_only() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    ctrl.on_remote_input(envelope(count=25))
    assert ctrl.decide(clock.monotonic()).mode is ControllerMode.LOCAL_PLUS_REMOTE

    ctrl.on_revoke(FLOW_UID, 1)
    assert ctrl.remote_reading is None
    assert ctrl.current_flow_uid is None
    assert ctrl.current_flow_revision is None
    assert ctrl.decide(clock.monotonic()) == Decision(12, ControllerMode.LOCAL_ONLY)


def test_non_matching_revoke_does_not_clear_current_remote() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    ctrl.on_remote_input(envelope(count=25))

    ctrl.on_revoke("other-flow-uid", 1)
    ctrl.on_revoke(FLOW_UID, 2)
    assert ctrl.remote_reading is not None
    assert ctrl.decide(clock.monotonic()) == Decision(17, ControllerMode.LOCAL_PLUS_REMOTE)


def test_revoke_for_other_flow_with_expired_remote_is_safe() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    ctrl.on_remote_input(envelope(count=25))
    clock.advance(5.0)
    assert ctrl.decide(clock.monotonic()).mode is ControllerMode.LOCAL_ONLY
    ctrl.on_revoke(FLOW_UID, 1)
    assert ctrl.decide(clock.monotonic()).mode is ControllerMode.LOCAL_ONLY


def test_on_local_rejects_wrong_domain_or_resource_or_type() -> None:
    ctrl, _ = controller()
    with pytest.raises(ValueError):
        ctrl.on_local(observation(resource_id="sensor-b"))
    with pytest.raises(ValueError):
        ctrl.on_local(observation(domain_id="intersection-b", resource_id="sensor-b", boot_id=OTHER_BOOT_ID))
    with pytest.raises(TypeError):
        ctrl.on_local("not an observation")  # type: ignore[arg-type]


def test_on_remote_input_rejects_wrong_target_or_type() -> None:
    ctrl, _ = controller()
    with pytest.raises(ValueError):
        ctrl.on_remote_input(envelope(target_slot="other-slot"))
    with pytest.raises(ValueError):
        ctrl.on_remote_input(envelope(target_domain="intersection-b"))
    with pytest.raises(TypeError):
        ctrl.on_remote_input("not an envelope")  # type: ignore[arg-type]


def test_invalid_revoke_arguments_are_rejected() -> None:
    ctrl, _ = controller()
    with pytest.raises(ValueError):
        ctrl.on_revoke("uid/with/slash", 1)
    with pytest.raises(ValueError):
        ctrl.on_revoke(FLOW_UID, 0)
    with pytest.raises(ValueError):
        ctrl.on_revoke(FLOW_UID, True)


def test_decide_rejects_clock_regression_and_non_finite_values() -> None:
    ctrl, clock = controller()
    clock.advance(10.0)
    ctrl.on_remote_input(envelope(count=25))
    with pytest.raises(ValueError):
        ctrl.decide(9.999)
    with pytest.raises(ValueError):
        ctrl.decide(nan)
    with pytest.raises(ValueError):
        ctrl.decide(True)


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_green_seconds": 11},
        {"max_green_seconds": 4},
        {"base_green_seconds": 0},
        {"fixed_green_seconds": 4},
        {"fixed_green_seconds": 21},
        {"remote_timeout_seconds": 0},
        {"remote_timeout_seconds": True},
    ],
)
def test_timing_limits_validate_bounds(overrides: dict) -> None:
    with pytest.raises(ValueError):
        TimingLimits(**overrides)


def test_timing_policy_rejects_wrong_argument_types_and_accepts_zero_counts() -> None:
    policy = TimingPolicy()
    assert policy.decide(None, None, TimingLimits()) == Decision(10, ControllerMode.LOCAL_ONLY)
    assert policy.decide(observation(count=0), None, TimingLimits()) == Decision(
        10, ControllerMode.LOCAL_ONLY
    )
    with pytest.raises(TypeError):
        policy.decide("bad", None, TimingLimits())  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        policy.decide(None, None, "bad")  # type: ignore[arg-type]


def test_silent_local_sensor_falls_back_to_fixed_timing_at_timeout() -> None:
    """Spec §7.4: a missing local sensor selects fixed timing (E1)."""

    ctrl, clock = controller(TimingLimits(fixed_green_seconds=8))
    ctrl.on_local(observation(count=10))
    clock.advance(4.999)
    assert ctrl.decide(clock.monotonic()) == Decision(12, ControllerMode.LOCAL_ONLY)
    clock.advance(0.001)
    assert ctrl.decide(clock.monotonic()) == Decision(8, ControllerMode.LOCAL_ONLY)
    assert ctrl.local_reading is None


def test_silent_local_sensor_ignores_fresh_remote_and_recovers() -> None:
    ctrl, clock = controller()
    ctrl.on_local(observation(count=10))
    clock.advance(5.0)
    ctrl.on_remote_input(envelope(count=25))
    assert ctrl.decide(clock.monotonic()) == Decision(10, ControllerMode.LOCAL_ONLY)
    ctrl.on_local(observation(count=10))
    assert ctrl.decide(clock.monotonic()) == Decision(17, ControllerMode.LOCAL_PLUS_REMOTE)


def test_local_timeout_is_validated() -> None:
    with pytest.raises(ValueError):
        TimingLimits(local_timeout_seconds=0)
