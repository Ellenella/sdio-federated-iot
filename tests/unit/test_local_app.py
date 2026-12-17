"""In-process tests of the local loop (sensor -> controller -> light).

Evidence level U: fake clock, InMemoryBus, one process.  These check the
E1 logic (legal phases, local-only mode, fixed-timing fallback) and the
remote-input/revoke handling at the stable input boundary; they are NOT E1.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

import pytest
import yaml

from sdio_federated_iot.common.bus import InMemoryBus
from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.config import DomainConfig
from sdio_federated_iot.common.logging import REQUIRED_KEYS, EventLogger
from sdio_federated_iot.common.models import LightCommand, LightState, RouteEnvelope
from sdio_federated_iot.domain import local_app
from sdio_federated_iot.domain.local_app import build_local_domain, run_local_domain
from sdio_federated_iot.domain.sensor import build_observation
from sdio_federated_iot.evaluation.phase_check import check_transitions, read_jsonl

ROOT = Path(__file__).resolve().parents[2]
START_UTC = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
BOOT = UUID("b7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
REMOTE_BOOT = UUID("c7f4a8cc-1b4e-4d7e-923b-7ca31b63bdce")
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"


def config_a(**sensor) -> DomainConfig:
    data = yaml.safe_load((ROOT / "configs" / "domain-a.example.yaml").read_text(encoding="utf-8"))
    data = copy.deepcopy(data)
    data["sensor"].update(sensor)
    return DomainConfig.model_validate(data)


def make(config: DomainConfig | None = None):
    clock = FakeClock(monotonic=1000.0, utc=START_UTC)
    bus = InMemoryBus()
    log = io.StringIO()
    domain = build_local_domain(
        config or config_a(), bus=bus, clock=clock, run_id="test", stream=log, boot_id=BOOT
    )

    async def fake_sleep(seconds: float) -> None:
        clock.advance(seconds)

    def run(seconds: float, **kwargs) -> None:
        asyncio.run(
            run_local_domain(domain, clock=clock, duration_seconds=seconds, sleep=fake_sleep, **kwargs)
        )

    return domain, clock, bus, log, run


def records(log: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in log.getvalue().splitlines()]


def commands(bus: InMemoryBus, domain) -> list[LightCommand]:
    return [LightCommand.model_validate_json(m.payload) for m in bus.on(domain.light.command_topic)]


def phase_report(log, config: DomainConfig):
    c = config.controller
    return check_transitions(
        records(log), domain=config.domain_id, min_green=c.min_green_seconds,
        max_green=c.max_green_seconds, yellow=c.yellow_seconds, red=c.red_seconds,
    )


def test_ten_simulated_minutes_have_only_legal_transitions_and_stay_local() -> None:
    config = config_a()
    domain, _clock, bus, log, run = make(config)
    run(600)

    report = phase_report(log, config)
    assert report.ok, report.errors
    assert report.transitions > 60
    # Profile [5,5,8,8,10,5] -> 10 + count//5 = 11 or 12 s after the first cycle.
    assert {round(g) for g in report.green_durations_s[1:]} <= {11, 12}
    assert {c.mode for c in commands(bus, domain)} == {"LOCAL_ONLY"}
    assert domain.sensor.published == 600
    modes = [r for r in records(log) if r["event"] == "controller_mode"]
    assert [m["mode"] for m in modes] == ["LOCAL_ONLY"]
    assert domain.controller.rejected_inputs == 0


def test_baseline_count_10_requests_12_second_green() -> None:
    config = config_a(profile=[10])
    domain, _clock, bus, log, run = make(config)
    run(60)
    assert commands(bus, domain)[-1].next_green_seconds == 12
    greens = phase_report(log, config).green_durations_s
    assert round(greens[-1]) == 12


def test_silent_sensor_falls_back_to_fixed_timing_within_timeout() -> None:
    config = config_a(profile=[25])  # 10 + 5 = 15 s while the sensor runs
    domain, _clock, bus, log, run = make(config)
    run(120, sensor_enabled=lambda elapsed: elapsed < 30)

    sent = commands(bus, domain)
    fixed = config.controller.effective_fixed_green_seconds
    assert sent[0].next_green_seconds == 15
    assert sent[-1].next_green_seconds == fixed
    # The fallback request is sent within the 5 s timeout (+1 tick) of the last sample.
    logged = records(log)
    last_sample = max(r["monotonic_ms"] for r in logged if r["event"] == "sensor_sample")
    first_fixed = next(
        r["monotonic_ms"] for r in logged
        if r["event"] == "light_command" and r["next_green_seconds"] == fixed
    )
    assert 5000 <= first_fixed - last_sample <= 5100
    assert phase_report(log, config).ok


def envelope_bytes(clock: FakeClock, count: int, sequence: int = 1) -> bytes:
    observation = build_observation(
        domain_id="intersection-b", resource_id="sensor-b", boot_id=REMOTE_BOOT,
        sequence=sequence, observed_at=clock.utc_now(), vehicle_count=count,
    )
    envelope = RouteEnvelope(
        flow_uid=UID, assignment_revision=1, target_domain="intersection-a",
        target_slot="upstream-traffic", observation=observation,
    )
    return envelope.model_dump_json().encode("utf-8")


def test_remote_input_then_revoke_switches_mode_and_back() -> None:
    config = config_a(profile=[10])
    domain, clock, bus, log, run = make(config)
    run(3)
    bus.publish(domain.controller.input_topic, envelope_bytes(clock, 25))
    run(1)
    assert commands(bus, domain)[-1] == LightCommand(
        light_id="light-a", next_green_seconds=17, mode="LOCAL_PLUS_REMOTE"
    )
    status = {"flow_uid": UID, "assignment_revision": 1, "active": False, "reason": "Revoked"}
    bus.publish(domain.controller.status_topic, json.dumps(status).encode())
    run(1)
    assert commands(bus, domain)[-1].next_green_seconds == 12
    assert commands(bus, domain)[-1].mode == "LOCAL_ONLY"
    events = [r["event"] for r in records(log)]
    assert "local_input" in events and "route_removed" in events


def test_remote_input_without_status_expires_at_timeout() -> None:
    domain, clock, bus, _log, run = make(config_a(profile=[10]))
    run(2)
    bus.publish(domain.controller.input_topic, envelope_bytes(clock, 25))
    run(4.5)
    assert commands(bus, domain)[-1].mode == "LOCAL_PLUS_REMOTE"
    run(1)
    assert commands(bus, domain)[-1].mode == "LOCAL_ONLY"


@pytest.mark.parametrize(
    "handler, payload",
    [
        ("on_input", b"{not json"),
        ("on_input", b'{"flow_uid":"x","flow_uid":"y"}'),
        ("on_input", b"\xff\xfe"),
        ("on_input", b"x" * (8 * 1024 + 1)),  # a broker could deliver it; the controller must refuse
        ("on_status", b'{"flow_uid":"u","assignment_revision":1,"active":true,"reason":"Revoked"}'),
        ("on_observation", b'{"schema":"traffic.observation.v1"}'),
    ],
)
def test_controller_rejects_malformed_inputs_without_changing_mode(handler, payload) -> None:
    domain, _clock, bus, log, run = make(config_a(profile=[10]))
    run(2)
    getattr(domain.controller, handler)("topic", payload)
    run(1)
    assert domain.controller.rejected_inputs == 1
    assert commands(bus, domain)[-1].mode == "LOCAL_ONLY"
    rejected = [r for r in records(log) if r["event"] == "input_rejected"]
    assert len(rejected) == 1 and "payload" not in json.dumps(rejected[0]).lower()


def test_controller_rejects_wrong_target_envelope() -> None:
    domain, clock, bus, _log, run = make(config_a(profile=[10]))
    run(2)
    data = json.loads(envelope_bytes(clock, 25))
    data["target_slot"] = "other-slot"
    bus.publish(domain.controller.input_topic, json.dumps(data).encode())
    run(1)
    assert domain.controller.rejected_inputs == 1
    assert commands(bus, domain)[-1].mode == "LOCAL_ONLY"


@pytest.mark.parametrize(
    "command",
    [
        {"light_id": "light-a", "next_green_seconds": 21, "mode": "LOCAL_ONLY"},
        {"light_id": "light-a", "next_green_seconds": 4, "mode": "LOCAL_ONLY"},
        {"light_id": "light-b", "next_green_seconds": 12, "mode": "LOCAL_ONLY"},
        {"light_id": "light-a", "next_green_seconds": 12, "mode": "LOCAL_ONLY", "phase": "RED"},
        {"light_id": "light-a", "next_green_seconds": "12", "mode": "LOCAL_ONLY"},
    ],
)
def test_light_rejects_out_of_range_foreign_or_forced_commands(command) -> None:
    domain, _clock, bus, log, run = make()
    run(1)
    phase_before = domain.light_machine.phase
    bus.publish(domain.light.command_topic, json.dumps(command).encode())
    assert domain.light.rejected_commands == 1
    assert domain.light_machine.phase is phase_before
    assert any(r["event"] == "light_command_rejected" for r in records(log))


def test_light_publishes_state_on_every_transition() -> None:
    domain, _clock, bus, _log, run = make(config_a(profile=[10]))
    run(40)
    states = [LightState.model_validate_json(m.payload).phase for m in bus.on(domain.light.state_topic)]
    assert states[:4] == ["GREEN", "YELLOW", "RED", "GREEN"]


def test_phase_check_flags_illegal_order_and_wrong_duration() -> None:
    def rec(ms, to, frm, green=10):
        return {"component": "light", "event": "light_transition", "domain": "intersection-a",
                "monotonic_ms": ms, "to_phase": to, "from_phase": frm, "green_seconds": green}

    good = [rec(0, "GREEN", None), rec(10_000, "YELLOW", "GREEN"), rec(13_000, "RED", "YELLOW"),
            rec(23_000, "GREEN", "RED")]
    kwargs = dict(domain="intersection-a", min_green=5, max_green=20, yellow=3, red=10)
    assert check_transitions(good, **kwargs).ok
    skipped = [rec(0, "GREEN", None), rec(10_000, "RED", "GREEN")]
    assert any("illegal" in e for e in check_transitions(skipped, **kwargs).errors)
    short_yellow = [rec(0, "GREEN", None), rec(10_000, "YELLOW", "GREEN"), rec(11_000, "RED", "YELLOW")]
    assert any("YELLOW lasted" in e for e in check_transitions(short_yellow, **kwargs).errors)
    assert not check_transitions([], **kwargs).ok


def test_event_logger_schema_and_credential_guard() -> None:
    stream = io.StringIO()
    logger = EventLogger(component="c", domain="intersection-a", run_id="r",
                         clock=FakeClock(utc=START_UTC), stream=stream, host="pc1")
    record = logger.emit("sensor_sample", sequence=3, reason=None)
    assert all(k in record for k in REQUIRED_KEYS) and "reason" not in record
    assert json.loads(stream.getvalue())["ts_utc"] == "2026-12-17T12:00:00.000Z"
    for bad in ({"password": "x"}, {"wamp_ticket": "x"}, {"run_id": "x"}):
        with pytest.raises(ValueError):
            logger.emit("e", **bad)
    with pytest.raises(ValueError):
        logger.emit("e", level="LOUD")


@pytest.mark.parametrize("topic", ["", "a/+/b", "a/#", "a\x00b"])
def test_in_memory_bus_rejects_wildcards(topic) -> None:
    bus = InMemoryBus()
    with pytest.raises(ValueError):
        bus.publish(topic, b"{}")
    with pytest.raises(ValueError):
        asyncio.run(bus.subscribe(topic, lambda t, p: None))


def test_cli_dry_run_writes_checkable_log(tmp_path: Path) -> None:
    log_file = tmp_path / "dry.jsonl"
    code = local_app.main([
        "--config", str(ROOT / "configs" / "domain-a.example.yaml"),
        "--bus", "memory", "--duration", "0.5", "--run-id", "cli-test", "--log-file", str(log_file),
    ])
    assert code == 0
    events = {r["event"] for r in read_jsonl(log_file)}
    assert {"sensor_sample", "light_transition", "controller_mode"} <= events
    assert {r["run_id"] for r in read_jsonl(log_file)} == {"cli-test"}


class CreepingClock(FakeClock):
    """Advances a little on every read, like a real monotonic clock."""

    def monotonic(self) -> float:
        self.advance(0.0001)
        return super().monotonic()


def test_loop_survives_clock_moving_between_reads() -> None:
    """Regression: a sample stamped after the tick's ``now`` crashed decide()."""

    config = config_a(profile=[10])
    clock = CreepingClock(monotonic=1000.0, utc=START_UTC)
    log = io.StringIO()
    domain = build_local_domain(config, bus=InMemoryBus(), clock=clock, run_id="t", stream=log, boot_id=BOOT)

    async def fake_sleep(seconds: float) -> None:
        clock.advance(seconds)

    asyncio.run(run_local_domain(domain, clock=clock, duration_seconds=120, sleep=fake_sleep))
    assert domain.sensor.published >= 100
    assert phase_report(log, config).ok
