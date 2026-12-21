"""ISOLATED: SQLite loss/corruption fail-closed, single writer, migrations."""

from __future__ import annotations

import sqlite3

import pytest

from federation.errors import FailClosedError
from federation.sqlite_store import _SCHEMA_V1, SCHEMA_VERSION, SqliteStore, _split_sql

pytestmark = pytest.mark.isolated


def test_fresh_database_migrates_to_current_version(tmp_path):
    s = SqliteStore(tmp_path / "db.sqlite3", create_if_missing=True)
    s.open()
    assert s.schema_version() == SCHEMA_VERSION == 2
    with s.read() as r:
        assert r.c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    s.close()


def test_missing_database_fails_closed_without_explicit_init(tmp_path):
    s = SqliteStore(tmp_path / "gone.sqlite3")
    with pytest.raises(FailClosedError, match="missing"):
        s.open()
    with pytest.raises(FailClosedError):
        s.ensure_writable()
    assert not (tmp_path / "gone.sqlite3").exists()


def test_unsupported_future_schema_fails_closed(tmp_path):
    path = tmp_path / "db.sqlite3"
    s = SqliteStore(path, create_if_missing=True)
    s.open()
    s.ensure_writable().execute("UPDATE schema_meta SET value='999' WHERE key='schema_version'")
    s.close()
    s2 = SqliteStore(path)
    with pytest.raises(FailClosedError, match="unsupported"):
        s2.open()


def test_corrupted_file_fails_closed(tmp_path):
    path = tmp_path / "db.sqlite3"
    s = SqliteStore(path, create_if_missing=True)
    s.open()
    s.close()
    for suffix in ("-wal", "-shm"):
        p = tmp_path / f"db.sqlite3{suffix}"
        if p.exists():
            p.unlink()
    data = bytearray(path.read_bytes())
    data[100:4096] = b"\xff" * (4096 - 100)
    path.write_bytes(bytes(data))
    s2 = SqliteStore(path)
    with pytest.raises(FailClosedError):
        s2.open()
    assert s2.fail_closed


def test_second_writer_fails_closed(tmp_path):
    path = tmp_path / "db.sqlite3"
    s1 = SqliteStore(path, create_if_missing=True)
    s1.open()
    s2 = SqliteStore(path)
    with pytest.raises(FailClosedError, match="writer"):
        s2.open()
    s1.close()
    s2b = SqliteStore(path)
    s2b.open()  # lock released => allowed
    s2b.close()


def test_failed_migration_rolls_back_and_fails_closed(tmp_path):
    """v1 data with an ambiguous board identity cannot get the v2 unique
    index: the whole 1->2 step must roll back and leave version 1 intact."""
    path = tmp_path / "v1.sqlite3"
    conn = sqlite3.connect(path)
    for stmt in _split_sql(_SCHEMA_V1):
        conn.execute(stmt)
    conn.execute("INSERT INTO schema_meta VALUES ('schema_version','1')")
    conn.execute("INSERT INTO board_mappings VALUES ('intersection-b','s1','lab','uid-1','board-1')")
    conn.execute("INSERT INTO board_mappings VALUES ('intersection-b','s2','lab','uid-1','board-2')")
    conn.commit()
    conn.close()

    s = SqliteStore(path)
    with pytest.raises(FailClosedError, match="rolled back"):
        s.open()
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0] == "1"
    cols = [r[1] for r in conn.execute("PRAGMA table_info(routes)")]
    assert "upper_expiry_mono" not in cols  # partial ALTERs rolled back
    conn.close()


def test_v1_routes_migrate_to_v2_states(tmp_path):
    path = tmp_path / "v1.sqlite3"
    conn = sqlite3.connect(path)
    for stmt in _split_sql(_SCHEMA_V1):
        conn.execute(stmt)
    conn.execute("INSERT INTO schema_meta VALUES ('schema_version','1')")
    conn.execute(
        "INSERT INTO routes VALUES ('f',1,1,'destination','a','b','s','a','t','x',10,'sess','acked_destination',NULL,1.0)"
    )
    conn.commit()
    conn.close()
    s = SqliteStore(path)
    s.open()
    with s.read() as r:
        assert r.route("f", 1, "destination")["state"] == "active"
    s.close()


def test_fail_closed_blocks_writes(store):
    store._mark_fail_closed("simulated corruption")
    with pytest.raises(FailClosedError):
        with store.transaction() as tx:
            tx.set_meta("x", "y")
