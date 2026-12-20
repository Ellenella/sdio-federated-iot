"""Static checks of Broker A ACL files against the code's topics (spec §11.1).

Evaluates the ACL text with Mosquitto's topic-pattern rules (``+`` one
level, trailing ``#`` the rest).  This proves the files say what the spec
says; it does NOT prove a running Mosquitto enforces them — that is Gate 2,
verified by delivery on the real broker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sdio_federated_iot.common.bus import InMemoryBus
from sdio_federated_iot.common.clock import FakeClock
from sdio_federated_iot.common.config import load_domain_config
from sdio_federated_iot.common.topics import (
    input_status,
    light_command,
    light_state,
    local_input,
    local_observation,
    peer_ingress,
    snapshot_request,
    snapshot_response,
)
from sdio_federated_iot.domain.local_app import build_local_domain

ROOT = Path(__file__).resolve().parents[2]
ACL_DIR = ROOT / "configs" / "mosquitto"
UID = "a3c95c21-6ea4-4fa2-b38c-142b78132968"
REQ = "6f1c2a9e-4b7d-4e0a-9c3f-2d8e5b1a7c40"
A = "intersection-a"
INPUT = local_input(A, "upstream-traffic", "controller-a")
STATUS = input_status(A, "upstream-traffic", "controller-a")
INGRESS = peer_ingress(A, "intersection-b", UID, 1)


def parse_acl(path: Path) -> dict[str, list[tuple[str, str]]]:
    rules: dict[str, list[tuple[str, str]]] = {}
    user = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts[0] == "user":
            user = parts[1]
            rules.setdefault(user, [])
        elif parts[0] == "topic":
            assert user is not None, f"topic before user in {path.name}"
            access, pattern = (parts[1], parts[2]) if len(parts) == 3 else ("readwrite", parts[1])
            assert access in ("read", "write"), f"use explicit read/write: {line}"
            rules[user].append((access, pattern))
        else:
            raise AssertionError(f"unexpected ACL line: {line}")
    return rules


def matches(pattern: str, topic: str) -> bool:
    p, t = pattern.split("/"), topic.split("/")
    for i, seg in enumerate(p):
        if seg == "#":
            assert i == len(p) - 1
            return True
        if i >= len(t) or (seg != "+" and seg != t[i]):
            return False
    return len(p) == len(t)


def allowed(rules, user: str, access: str, topic: str) -> bool:
    return any(a == access and matches(pat, topic) for a, pat in rules.get(user, []))


LOCAL = parse_acl(ACL_DIR / "broker-a-local.acl")
PEER = parse_acl(ACL_DIR / "broker-a-peer.acl")


def test_acl_users_are_exactly_the_spec_roles() -> None:
    assert set(LOCAL) == {"sensor-a", "controller-a", "light-a", "agent-a", "requester-a"}
    assert set(PEER) == {"peer-b"}


def test_local_services_topics_are_permitted_for_their_roles() -> None:
    config = load_domain_config(ROOT / "configs" / "domain-a.example.yaml")
    d = build_local_domain(config, bus=InMemoryBus(), clock=FakeClock(), run_id="acl")
    assert allowed(LOCAL, "sensor-a", "write", d.sensor.topic)
    for topic in (d.controller.observation_topic, d.controller.input_topic, d.controller.status_topic):
        assert allowed(LOCAL, "controller-a", "read", topic)
    assert allowed(LOCAL, "controller-a", "write", d.controller.command_topic)
    assert allowed(LOCAL, "controller-a", "read", d.light.state_topic)
    assert allowed(LOCAL, "light-a", "read", d.light.command_topic)
    assert allowed(LOCAL, "light-a", "write", d.light.state_topic)


def test_only_agent_writes_stable_input_and_status() -> None:
    for topic in (INPUT, STATUS):
        writers = {u for u in LOCAL if allowed(LOCAL, u, "write", topic)}
        assert writers == {"agent-a"}
        assert not allowed(PEER, "peer-b", "write", topic)


def test_only_controller_commands_the_light() -> None:
    topic = light_command(A, "light-a")
    assert {u for u in LOCAL if allowed(LOCAL, u, "write", topic)} == {"controller-a"}
    assert not allowed(PEER, "peer-b", "write", topic)


def test_peer_b_writes_only_its_ingress_prefix_and_reads_nothing() -> None:
    assert allowed(PEER, "peer-b", "write", INGRESS)
    assert all(access == "write" for access, _ in PEER["peer-b"])
    for topic in (
        peer_ingress("intersection-b", A, UID, 1),  # A's ingress at B, wrong direction
        INGRESS.replace("/intersection-b/", "/intersection-c/"),
        local_observation(A, "sensor-a"),
        light_state(A, "light-a"),
        snapshot_request(A),
    ):
        assert not allowed(PEER, "peer-b", "write", topic)
    assert not allowed(PEER, "peer-b", "read", INGRESS)


def test_controller_never_reads_peer_ingress() -> None:
    assert not allowed(LOCAL, "controller-a", "read", INGRESS)
    assert allowed(LOCAL, "agent-a", "read", INGRESS)


def test_requester_round_trip_and_nothing_else() -> None:
    assert allowed(LOCAL, "requester-a", "write", snapshot_request(A))
    assert allowed(LOCAL, "requester-a", "read", snapshot_response(A, REQ))
    assert allowed(LOCAL, "agent-a", "read", snapshot_request(A))
    assert allowed(LOCAL, "agent-a", "write", snapshot_response(A, REQ))
    assert not allowed(LOCAL, "requester-a", "write", INPUT)
    assert not allowed(LOCAL, "requester-a", "read", local_observation(A, "sensor-a"))


@pytest.mark.parametrize("pattern,topic,expected", [
    ("a/#", "a/b/c", True), ("a/+/c", "a/b/c", True), ("a/+", "a/b/c", False),
    ("a/b", "a/b/c", False), ("a/b/c", "a/b", False),
])
def test_matcher(pattern, topic, expected) -> None:
    assert matches(pattern, topic) is expected


# --- the Gate 2 smoke matrix must agree with the ACL files ------------------

from sdio_federated_iot.evaluation.broker_smoke import (  # noqa: E402
    local_matrix,
    role_usernames,
    verdict,
)


def test_smoke_matrix_expectations_match_the_acl_files() -> None:
    config = load_domain_config(ROOT / "configs" / "domain-a.example.yaml")
    users = role_usernames(config)
    assert set(users.values()) == set(LOCAL)
    for probe in local_matrix(config):
        acl_says = allowed(LOCAL, users[probe.publisher], "write", probe.topic) and allowed(
            LOCAL, users[probe.observer], "read", probe.topic
        )
        assert acl_says == probe.expect_delivered, probe.name
        # The observer must be able to read, otherwise "not delivered" proves nothing.
        assert allowed(LOCAL, users[probe.observer], "read", probe.topic), probe.name


def test_smoke_matrix_covers_every_forbidden_stable_input_writer() -> None:
    config = load_domain_config(ROOT / "configs" / "domain-a.example.yaml")
    forgers = {p.publisher for p in local_matrix(config) if p.topic == INPUT and not p.expect_delivered}
    assert forgers == {"sensor", "controller", "requester"}


def test_verdict() -> None:
    config = load_domain_config(ROOT / "configs" / "domain-a.example.yaml")
    probe = local_matrix(config)[1]  # sensor forges stable input
    assert verdict(probe, delivered=False)["pass"] is True
    assert verdict(probe, delivered=True)["pass"] is False
