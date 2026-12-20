"""Shared helpers for isolated tests (fake clocks, in-process calls only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from federation.board_verifier import BoardVerifier, StaticEvidenceSource, matched
from federation.clocks import FakeClocks
from federation.contracts import (
    ROLE_AGENT,
    ROLE_RECONCILER,
    PollOutcomeKind,
    RouteRole,
    RunProfile,
    SessionInfo,
)
from federation.coordinator import Coordinator

A, B = "intersection-a", "intersection-b"
SCHEMA = "traffic.observation.v1"
# A's registered input slots (spec §8.1 controller-input; internal inventory names).
A_INVENTORY = [
    {"resource_id": "light-a", "kind": "actuator", "exportable": False},
    {"resource_id": "controller-a-remote-input", "kind": "controller-input", "exportable": False,
     "metadata": {"capability": "vehicle-count", "schema": SCHEMA, "slot": "remote-input-1"}},
    {"resource_id": "controller-a-remote-input-2", "kind": "controller-input", "exportable": False,
     "metadata": {"capability": "vehicle-count", "schema": SCHEMA, "slot": "remote-input-2"}},
]


def b_inventory(exportable: bool = True) -> list:
    return [{"resource_id": "sensor-b", "kind": "sensor", "exportable": exportable,
             "metadata": {"capability": "vehicle-count", "schema": SCHEMA}}]
RECONCILER = SessionInfo(domain_id="sdio-reconciler", session_id="rec-1",
                         authid="sdio-reconciler", authrole=ROLE_RECONCILER)


def agent_session(domain_id: str, session_id: str = "sess-1") -> SessionInfo:
    return SessionInfo(domain_id=domain_id, session_id=session_id, authid=domain_id, authrole=ROLE_AGENT)


def intent(uid: str = "flow-1", generation: int = 1, target: str = "remote-input-1",
           enabled: bool = True, deleting: bool = False, src_res: str = "sensor-b") -> dict[str, Any]:
    return {"flow_uid": uid, "generation": generation, "source_domain": B, "source_resource": src_res,
            "destination_domain": A, "destination_target": target, "schema": SCHEMA,
            "enabled": enabled, "deleting": deleting}


def integrated_boards(clocks: FakeClocks, external: str = "board-1") -> tuple[BoardVerifier, StaticEvidenceSource]:
    src = StaticEvidenceSource(observation=matched("lab", "uid-1", external))
    return BoardVerifier(profile=RunProfile.INTEGRATED, evidence_source=src, clock=clocks), src


@dataclass
class Harness:
    coord: Coordinator
    clocks: FakeClocks
    a: SessionInfo = field(default_factory=lambda: agent_session(A, "sess-a1"))
    b: SessionInfo = field(default_factory=lambda: agent_session(B, "sess-b1"))
    seq: int = 0
    last_intents: tuple = ()

    def register(self, which: str = "ab", exportable: bool = True) -> None:
        if "a" in which:
            self.coord.register(self.a, A_INVENTORY)
        if "b" in which:
            self.coord.register(self.b, b_inventory(exportable))

    def sync(self, *intents: dict[str, Any]) -> dict[str, Any]:
        self.seq += 1
        self.last_intents = intents
        return self.coord.sync_intents(RECONCILER, {"epoch": "e1", "seq": self.seq, "full": True,
                                                    "intents": list(intents)})

    def poll(self, who: SessionInfo):
        return self.coord.poll_assignments(who)

    def ack(self, who: SessionInfo, assignment, kind: str = "install") -> dict[str, Any]:
        return self.coord.ack_route(who, {"flow_uid": assignment.flow_uid,
                                          "route_revision": assignment.route_revision,
                                          "role": assignment.role.value, "kind": kind,
                                          "offer_seq": assignment.offer_seq})

    def ack_removal(self, who: SessionInfo, removal) -> dict[str, Any]:
        return self.coord.ack_route(who, {"flow_uid": removal.flow_uid, "route_revision": removal.route_revision,
                                          "role": removal.role.value, "kind": "removal"})

    def establish(self, *intents: dict[str, Any]):
        """Register A+B, sync, ACK destination then source. Returns (dest, src)."""
        self.register()
        self.sync(*(intents or (intent(),)))
        pa = self.poll(self.a)
        assert pa.outcome is PollOutcomeKind.OK and len(pa.assignments) == 1
        dest = pa.assignments[0]
        assert dest.role is RouteRole.DESTINATION
        self.ack(self.a, dest)
        pb = self.poll(self.b)
        assert len(pb.assignments) == 1
        src = pb.assignments[0]
        assert src.role is RouteRole.SOURCE
        self.ack(self.b, src)
        return dest, src

    def keepalive(self, seconds: float, step: float = 2.0) -> None:
        """Advance time while both agents poll and the reconciler resyncs."""
        t = 0.0
        while t < seconds:
            self.clocks.advance(step)
            t += step
            self.sync(*self.last_intents)
            for s in (self.a, self.b):
                r = self.poll(s)
                for asg in r.assignments:
                    self.ack(s, asg)
