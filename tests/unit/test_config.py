"""Unit tests for validated domain configuration."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from sdio_federated_iot.common.config import DomainConfig, load_domain_config

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = ROOT / "configs" / "domain-a.example.yaml"


def raw_example() -> dict:
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_load_example_config() -> None:
    config = load_domain_config(EXAMPLE_CONFIG)
    assert config.domain_id == "intersection-a"
    assert config.sensor_id == "sensor-a"
    assert config.controller_id == "controller-a"
    assert config.light_id == "light-a"
    assert config.remote_input_id == "controller-a-remote-input"
    assert config.remote_slot == "upstream-traffic"
    assert config.sensor.profile == [5, 5, 8, 8, 10, 5]
    assert config.sensor.export is False
    assert config.sensor.interval_seconds == 1
    assert config.controller.remote_timeout_seconds == 5
    assert config.controller.min_green_seconds == 5
    assert config.controller.base_green_seconds == 10
    assert config.controller.max_green_seconds == 20
    assert config.controller.fixed_green_seconds == 10
    assert config.controller.effective_fixed_green_seconds == 10
    assert config.controller.yellow_seconds == 3
    assert config.controller.red_seconds == 10
    assert config.mqtt.local_credential_ref == "LOCAL_MQTT_CREDENTIALS"
    assert config.mqtt.peer_ca_ref == "LAB_CA_PATH"
    assert config.wamp.secret_ref == "WAMP_SECRET"


def test_fixed_green_defaults_to_base_when_omitted() -> None:
    data = raw_example()
    del data["controller"]["fixed_green_seconds"]
    config = DomainConfig.model_validate(data)
    assert config.controller.fixed_green_seconds is None
    assert config.controller.effective_fixed_green_seconds == 10


def test_load_domain_config_from_temporary_file(tmp_path: Path) -> None:
    path = tmp_path / "domain.yaml"
    path.write_text(yaml.safe_dump(raw_example()), encoding="utf-8")
    config = load_domain_config(path)
    assert config.domain_id == "intersection-a"


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update(extra_key=True),
        lambda d: d.update(domain_id="intersection-c"),
        lambda d: d["wamp"].update(authid="intersection-b"),
        lambda d: d.update(sensor_id="sensor-b"),
        lambda d: d.update(controller_id="controller-b"),
        lambda d: d.update(light_id="light-b"),
        lambda d: d.update(remote_input_id="controller-b-remote-input"),
        lambda d: d["wamp"].update(url="ws://sdio-mgmt.lab:8443/ws"),
        lambda d: d["wamp"].update(url="wss://user:pass@sdio-mgmt.lab:8443/ws"),
        lambda d: d["wamp"].update(url="wss://sdio-mgmt.lab:8443/ws#fragment"),
        lambda d: d["wamp"].update(url="wss:///ws"),
        lambda d: d["mqtt"].update(local_port=0),
        lambda d: d["mqtt"].update(peer_port=65536),
        lambda d: d["mqtt"].update(local_port=True),
        lambda d: d["mqtt"].update(peer_advertised_host="intersection-a.lab/path"),
        lambda d: d["mqtt"].update(local_credential_ref=""),
        lambda d: d["sensor"].update(profile=[]),
        lambda d: d["sensor"].update(profile=[5, 101]),
        lambda d: d["sensor"].update(max_vehicle_count=200),
        lambda d: d["sensor"].update(export="false"),
        lambda d: d["sensor"].update(interval_seconds=0),
        lambda d: d["controller"].update(min_green_seconds=11),
        lambda d: d["controller"].update(max_green_seconds=4),
        lambda d: d["controller"].update(fixed_green_seconds=21),
        lambda d: d["controller"].update(remote_timeout_seconds=0),
        lambda d: d["controller"].update(yellow_seconds=True),
        lambda d: d["controller"].pop("base_green_seconds"),
    ],
)
def test_invalid_config_is_rejected(mutator) -> None:
    data = copy.deepcopy(raw_example())
    mutator(data)
    with pytest.raises(ValidationError):
        DomainConfig.model_validate(data)


def test_load_rejects_non_mapping_root(tmp_path: Path) -> None:
    path = tmp_path / "domain.yaml"
    path.write_text("- not\n- a\n- mapping\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_domain_config(path)


# --- Windows B keys (C3, provisional) and the domain-b example ---------------

EXAMPLE_B = ROOT / "configs" / "domain-b.example.yaml"


def raw_example_b() -> dict:
    data = yaml.safe_load(EXAMPLE_B.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_load_domain_b_example_with_peer() -> None:
    config = load_domain_config(EXAMPLE_B)
    assert config.domain_id == "intersection-b"
    assert config.sensor.export is True
    assert config.sensor.profile == [25, 25, 30, 30, 10, 10]
    peer = config.peers["intersection-a"]
    assert (peer.host, peer.port, peer.identity) == ("intersection-a.lab", 8883, "peer-b")
    assert peer.credential_ref == "PEER_B_MQTT_CREDENTIALS"
    assert config.mqtt.agent_credential_ref == "AGENT_MQTT_CREDENTIALS"
    assert config.mqtt.requester_credential_ref == "REQUESTER_MQTT_CREDENTIALS"
    assert config.wamp.ca_ref == "LAB_CA_PATH"


def test_domain_a_example_has_no_peers_and_role_refs() -> None:
    config = load_domain_config(EXAMPLE_CONFIG)
    assert config.peers == {}
    assert config.mqtt.agent_credential_ref == "AGENT_MQTT_CREDENTIALS"
    assert config.wamp.ca_ref == "LAB_CA_PATH"


def test_spec_minimal_config_without_b_keys_still_loads() -> None:
    data = raw_example()
    del data["peers"]
    for key in ("agent_credential_ref", "requester_credential_ref"):
        del data["mqtt"][key]
    del data["wamp"]["ca_ref"]
    config = DomainConfig.model_validate(data)
    assert config.peers == {}
    assert config.mqtt.agent_credential_ref is None
    assert config.wamp.ca_ref is None


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d["peers"].update({"intersection-b": d["peers"]["intersection-a"]}), id="self-peer"),
        pytest.param(lambda d: d["peers"].update({"intersection-c": d["peers"]["intersection-a"]}), id="unknown-domain"),
        pytest.param(lambda d: d["peers"]["intersection-a"].update(port=0), id="port-zero"),
        pytest.param(lambda d: d["peers"]["intersection-a"].update(port="8883"), id="port-string"),
        pytest.param(lambda d: d["peers"]["intersection-a"].update(host="a.lab:8883"), id="host-with-port"),
        pytest.param(lambda d: d["peers"]["intersection-a"].update(identity="Peer_B"), id="bad-identity"),
        pytest.param(lambda d: d["peers"]["intersection-a"].update(password="secret"), id="inline-secret"),
        pytest.param(lambda d: d["peers"]["intersection-a"].pop("ca_ref"), id="missing-ca"),
        pytest.param(lambda d: d["mqtt"].update(agent_credential_ref="has space"), id="bad-ref"),
        pytest.param(lambda d: d["wamp"].update(ca_ref=""), id="empty-wamp-ca"),
    ],
)
def test_invalid_b_keys_are_rejected(mutate) -> None:
    data = copy.deepcopy(raw_example_b())
    mutate(data)
    with pytest.raises(ValidationError):
        DomainConfig.model_validate(data)
