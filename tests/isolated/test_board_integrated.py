"""ISOLATED integrated-profile logic with a STATIC evidence double.
NOT R09/R10 evidence: no provider, no board, no Lightning Rod."""

from __future__ import annotations

import pytest

from federation.board_verifier import (
    BoardVerifier,
    EvidenceObservation,
    EvidenceStatus,
    matched,
)
from federation.contracts import RunProfile
from federation.coordinator import Coordinator
from federation.errors import BoardIneligibleError, StoreConflictError
from integrations.stack4things.adapter import ReadOnlyBoardAdapter
from tests.isolated.helpers import B, Harness, agent_session, intent, integrated_boards

pytestmark = pytest.mark.isolated


@pytest.fixture
def ih(store, clocks):
    boards, src = integrated_boards(clocks)
    coord = Coordinator.create(store, profile=RunProfile.INTEGRATED, boards=boards, clock=clocks)
    harness = Harness(coord, clocks)
    harness.src = src  # type: ignore[attr-defined]
    return harness


def test_integrated_without_evidence_source_refuses_construction(clocks):
    with pytest.raises(BoardIneligibleError, match="no silent downgrade"):
        BoardVerifier(profile=RunProfile.INTEGRATED, clock=clocks)


def test_profile_mismatch_refused(store, clocks):
    with pytest.raises(Exception):
        Coordinator.create(store, profile=RunProfile.INTEGRATED,
                           boards=BoardVerifier(profile=RunProfile.ISOLATED, clock=clocks), clock=clocks)


def test_no_mapping_no_grant(ih):
    ih.register()
    ih.sync(intent())
    ih.coord.tick()
    st = ih.coord.flow_status_for("flow-1")
    assert st["decision"] == "denied" and "boardMapping" in st["reason"]


def test_mapping_plus_fresh_evidence_grants_capped_by_proof(ih, clocks):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.coord.tick()  # refresh at t0 -> evidence until t0+6
    ih.sync(intent())
    clocks.advance(1.5)
    dest = ih.poll(ih.a).assignments[0]
    assert dest.lease_seconds == 4  # int(6 - 1.5) whole seconds, < default 10
    assert dest.admitted_external_board_id == "board-1"
    assert dest.admitted_managed_uid == "uid-1"


def test_soft_failure_does_not_extend_evidence(ih, clocks):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.coord.tick()
    ih.sync(intent())
    ih.src.observation = EvidenceObservation(EvidenceStatus.SOFT_FAILURE)
    for _ in range(3):
        clocks.advance(2.0)
        ih.coord.tick()
    ih.sync(intent())
    assert ih.poll(ih.a).assignments == ()  # 6 s passed, no refresh => no proof


def test_refresh_rate_limited_and_never_in_request_paths(ih, clocks):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.coord.tick()
    calls = ih.src.calls
    ih.coord.tick()  # within 2 s refresh interval
    assert ih.src.calls == calls
    ih.sync(intent())
    before = ih.src.calls
    ih.poll(ih.a)
    ih.coord.discover(ih.a)
    assert ih.src.calls == before  # poll/discover never call the provider


@pytest.mark.parametrize("status", [EvidenceStatus.OFFLINE, EvidenceStatus.MISMATCH, EvidenceStatus.NOT_FOUND])
def test_definite_failure_invalidates_and_recovery_needs_fresh_revision(ih, clocks, status):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.coord.tick()
    ih.sync(intent())
    dest = ih.poll(ih.a).assignments[0]
    ih.ack(ih.a, dest)
    ih.src.observation = EvidenceObservation(status)
    clocks.advance(2.0)
    ih.coord.tick()
    pa = ih.poll(ih.a)
    assert pa.assignments == () and [r.route_revision for r in pa.removals] == [1]
    ih.ack_removal(ih.a, pa.removals[0])
    ih.src.observation = matched("lab", "uid-1", "board-1")
    clocks.advance(2.0)
    ih.sync(intent())
    ih.coord.tick()
    assert ih.poll(ih.a).assignments[0].route_revision == 2


def test_identity_mismatch_from_provider_is_definite(ih, clocks):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.src.observation = matched("lab", "uid-OTHER", "board-1")
    ih.coord.tick()
    ih.sync(intent())
    assert "board ineligible" in ih.coord.flow_status_for("flow-1")["reason"]


def test_authenticated_board_id_must_match(ih):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.src.observation = matched("lab", "uid-1", "board-1", authenticated_board_id="board-2")
    ih.coord.tick()
    ih.sync(intent())
    assert ih.coord.flow_status_for("flow-1")["decision"] == "denied"


def test_mapping_change_retires_route_and_new_mapping_is_admissible(ih, clocks):
    ih.register()
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.coord.tick()
    ih.sync(intent())
    dest = ih.poll(ih.a).assignments[0]
    ih.ack(ih.a, dest)
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-2", "board-2")  # no K8s generation change
    pa = ih.poll(ih.a)
    assert [r.route_revision for r in pa.removals] == [1]
    ih.ack_removal(ih.a, pa.removals[0])
    ih.src.observation = matched("lab", "uid-2", "board-2")
    clocks.advance(2.0)
    ih.coord.tick()
    new = ih.poll(ih.a).assignments[0]
    assert new.route_revision == 2 and new.admitted_external_board_id == "board-2"


def test_duplicate_board_identity_rejected(ih):
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    with pytest.raises(StoreConflictError):
        ih.coord.set_board_mapping(B, "sensor-c", "lab", "uid-1", "board-9")
    with pytest.raises(StoreConflictError):
        ih.coord.set_board_mapping(B, "sensor-c", "lab", "uid-9", "board-1")


def test_discovery_hides_ineligible_in_integrated(ih, clocks):
    ih.register()
    assert ih.coord.discover(ih.a)["resources"] == []
    ih.coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    ih.coord.tick()
    assert [r["resource_id"] for r in ih.coord.discover(ih.a)["resources"]] == ["sensor-b"]


def test_unwired_s4t_adapter_never_admits(store, clocks):
    boards = BoardVerifier(profile=RunProfile.INTEGRATED, evidence_source=ReadOnlyBoardAdapter(), clock=clocks)
    coord = Coordinator.create(store, profile=RunProfile.INTEGRATED, boards=boards, clock=clocks)
    h = Harness(coord, clocks)
    h.register()
    coord.set_board_mapping(B, "sensor-b", "lab", "uid-1", "board-1")
    coord.tick()
    h.sync(intent())
    assert h.poll(h.a).assignments == ()
    assert coord.flow_status_for("flow-1")["decision"] == "denied"
