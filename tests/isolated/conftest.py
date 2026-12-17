"""Isolated test fixtures - NOT R01-R10, LAN or provider evidence."""

from __future__ import annotations

import pytest

from federation.board_verifier import BoardVerifier
from federation.clocks import FakeClocks
from federation.contracts import RunProfile
from federation.coordinator import Coordinator
from federation.sqlite_store import SqliteStore
from tests.isolated.helpers import Harness


@pytest.fixture
def clocks() -> FakeClocks:
    return FakeClocks(mono=1000.0, wall=1_700_000_000.0)


@pytest.fixture
def store(tmp_path):
    s = SqliteStore(path=tmp_path / "coordinator.sqlite3", create_if_missing=True)
    s.open()
    yield s
    s.close()


@pytest.fixture
def isolated_coordinator(store, clocks) -> Coordinator:
    boards = BoardVerifier(profile=RunProfile.ISOLATED, clock=clocks)
    return Coordinator.create(store, profile=RunProfile.ISOLATED, boards=boards, clock=clocks)


@pytest.fixture
def h(isolated_coordinator, clocks) -> Harness:
    return Harness(isolated_coordinator, clocks)
