"""Credential resolution and per-process entry points (bus injected, U level)."""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path

import pytest

from sdio_federated_iot.common.bus import InMemoryBus
from sdio_federated_iot.common.clock import SystemClock
from sdio_federated_iot.common.config import load_domain_config
from sdio_federated_iot.common.secrets import (
    SecretError,
    resolve_mqtt_credentials,
    resolve_path,
    resolve_text_secret,
    role_ref,
)
from sdio_federated_iot.domain import process
from sdio_federated_iot.domain.process import component_main, run_component

ROOT = Path(__file__).resolve().parents[2]
CONFIG_A = ROOT / "configs" / "domain-a.example.yaml"


def write_creds(tmp_path: Path, name: str, username: str, password: str = "s3cret-value") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"username": username, "password": password}), encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)
    return path


def test_role_ref_naming() -> None:
    assert role_ref("LOCAL_MQTT_CREDENTIALS", "sensor") == "LOCAL_MQTT_CREDENTIALS_SENSOR"
    assert role_ref("LOCAL", "traffic-controller") == "LOCAL_TRAFFIC_CONTROLLER"


def test_resolve_mqtt_credentials_and_hidden_password(tmp_path: Path) -> None:
    path = write_creds(tmp_path, "s.json", "sensor-a")
    creds = resolve_mqtt_credentials("REF", expected_username="sensor-a", env={"REF": str(path)})
    assert creds.username == "sensor-a" and creds.password == "s3cret-value"
    assert "s3cret" not in repr(creds)


@pytest.mark.parametrize(
    "content, expected_user, message",
    [
        ('{"username":"controller-a","password":"x"}', "sensor-a", "role identity"),
        ('{"username":"sensor-a"}', None, "expected exactly"),
        ('{"username":"sensor-a","password":"x","extra":1}', None, "expected exactly"),
        ('{"username":"sensor-a","password":""}', None, "expected exactly"),
        ("not json", None, "valid UTF-8 JSON"),
    ],
)
def test_bad_credentials_files_fail_without_leaking(tmp_path, content, expected_user, message) -> None:
    path = tmp_path / "c.json"
    path.write_text(content, encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)
    with pytest.raises(SecretError, match=message):
        resolve_mqtt_credentials("REF", expected_username=expected_user, env={"REF": str(path)})


def test_missing_reference_or_file(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match="not set"):
        resolve_path("NOPE", env={})
    with pytest.raises(SecretError, match="readable file"):
        resolve_path("REF", env={"REF": str(tmp_path / "missing.pem")})
    with pytest.raises(ValueError):
        resolve_path("HAS SPACE", env={})


def test_text_secret_is_one_line(tmp_path: Path) -> None:
    good = tmp_path / "t"
    good.write_text("ticket-abc\n", encoding="utf-8")
    bad = tmp_path / "u"
    bad.write_text("a\nb\n", encoding="utf-8")
    if os.name == "posix":
        good.chmod(0o600)
        bad.chmod(0o600)
    assert resolve_text_secret("T", env={"T": str(good)}) == "ticket-abc"
    with pytest.raises(SecretError):
        resolve_text_secret("U", env={"U": str(bad)})


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_world_readable_secret_is_refused(tmp_path: Path) -> None:
    path = write_creds(tmp_path, "w.json", "sensor-a")
    path.chmod(0o644)
    with pytest.raises(SecretError, match="chmod 600"):
        resolve_mqtt_credentials("REF", env={"REF": str(path)})


def test_component_main_uses_role_account_and_injected_bus(tmp_path: Path) -> None:
    creds = write_creds(tmp_path, "sensor.json", "sensor-a")
    seen = {}
    bus = InMemoryBus()

    async def factory(**kwargs):
        seen.update(kwargs)
        return bus

    log = tmp_path / "sensor.jsonl"
    code = component_main("sensor", ["--config", str(CONFIG_A), "--duration", "1.05",
                                     "--log-file", str(log), "--run-id", "smoke"],
                          bus_factory=factory, env={"LOCAL_MQTT_CREDENTIALS_SENSOR": str(creds)})
    assert code == 0
    assert seen["username"] == "sensor-a" and seen["client_id"] == "intersection-a-sensor"
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 1883)
    assert len(bus.on("domains/intersection-a/resources/sensor-a/observations")) >= 1
    events = [json.loads(line)["event"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert events[0] == "process_started" and events[-1] == "process_stopped"
    assert "s3cret" not in log.read_text(encoding="utf-8")


def test_component_main_refuses_another_roles_account(tmp_path: Path, capsys) -> None:
    creds = write_creds(tmp_path, "ctl.json", "controller-a")

    async def factory(**kwargs):  # must never be reached
        raise AssertionError("connected with the wrong role")

    code = component_main("sensor", ["--config", str(CONFIG_A)], bus_factory=factory,
                          env={"LOCAL_MQTT_CREDENTIALS_SENSOR": str(creds)})
    assert code == 2
    assert "role identity" in capsys.readouterr().err


def test_missing_adapter_is_reported_cleanly(tmp_path: Path, capsys, monkeypatch) -> None:
    # B's adapter is merged in, so simulate a checkout without it.
    from sdio_federated_iot.domain import mqtt_client

    monkeypatch.delattr(mqtt_client, "connect_local_bus")
    creds = write_creds(tmp_path, "light.json", "light-a")
    code = component_main("light", ["--config", str(CONFIG_A), "--duration", "0.1"],
                          env={"LOCAL_MQTT_CREDENTIALS_LIGHT": str(creds)})
    assert code == 3
    assert "mqtt_client" in capsys.readouterr().err


def test_three_processes_share_a_bus_and_run_legal_phases() -> None:
    """Three components as concurrent tasks on one bus, real clock, 1.5 s."""

    config = load_domain_config(CONFIG_A)
    bus, stream, clock = InMemoryBus(), io.StringIO(), SystemClock()

    async def scenario():
        stop = asyncio.Event()
        tasks = [asyncio.create_task(run_component(c, config, bus=bus, clock=clock,
                                                   logger_stream=stream, run_id="trio", stop=stop))
                 for c in ("light", "traffic_controller", "sensor")]
        await asyncio.sleep(1.5)
        stop.set()
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    events = {r["event"] for r in records}
    assert {"sensor_sample", "light_command", "controller_mode", "light_transition"} <= events
    commands = bus.on("domains/intersection-a/actuators/light-a/commands")
    assert commands and json.loads(commands[-1].payload)["mode"] == "LOCAL_ONLY"


def test_adapter_contract_names_are_stable() -> None:
    assert process.COMPONENTS == ("sensor", "light", "traffic_controller")
    assert callable(process.connect_local_bus)
