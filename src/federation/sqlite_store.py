"""Coordinator-owned SQLite persistence with fail-closed semantics.

- One logical writer: an exclusive OS file lock is held for the lifetime of
  the open store; a second coordinator process fails closed.
- Loss: an existing deployment opens with ``create_if_missing=False``; a
  missing database is NOT silently recreated as empty state.
- Corruption: ``PRAGMA quick_check`` and ``foreign_key_check`` on open; any
  non-integrity ``sqlite3.DatabaseError`` marks the store fail-closed.
- Versioned migrations run each step in its own transaction; a failed step
  rolls back and the store fails closed at the previous version.
- Short parameterized transactions only. Never await network I/O while a
  transaction is open (all callers are synchronous).
"""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional

from federation.errors import FailClosedError, StoreConflictError

SCHEMA_VERSION = 2

# Route states (v2).
ST_OFFERED = "offered"      # persisted, awaiting install ACK
ST_ACTIVE = "active"        # install ACKed by the bound session
ST_RETIRING = "retiring"    # withdrawn; awaiting removal ACK or upper-bound expiry
ST_REMOVED = "removed"      # removal ACKed (terminal)
ST_EXPIRED = "expired"      # conservative upper bound passed (terminal)
LIVE_STATES = (ST_OFFERED, ST_ACTIVE)
EFFECTIVE_STATES = (ST_OFFERED, ST_ACTIVE, ST_RETIRING)
TERMINAL_STATES = (ST_REMOVED, ST_EXPIRED)


# Version 1 DDL as originally shipped (kept verbatim so the 1 -> 2 migration
# path is exercised for every fresh database).
_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS domains (
    domain_id TEXT PRIMARY KEY,
    authid TEXT NOT NULL,
    last_session_id TEXT,
    last_seen_mono REAL,
    inventory_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    domain_id TEXT NOT NULL REFERENCES domains(domain_id),
    authid TEXT NOT NULL,
    authrole TEXT NOT NULL,
    opened_mono REAL NOT NULL,
    replaced_by TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS routes (
    flow_uid TEXT NOT NULL,
    route_revision INTEGER NOT NULL,
    flow_generation INTEGER NOT NULL,
    role TEXT NOT NULL,
    domain_id TEXT NOT NULL,
    source_domain TEXT NOT NULL,
    source_resource TEXT NOT NULL,
    destination_domain TEXT NOT NULL,
    destination_target TEXT NOT NULL,
    schema TEXT NOT NULL,
    lease_seconds INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    state TEXT NOT NULL,
    admitted_json TEXT,
    created_mono REAL NOT NULL,
    PRIMARY KEY (flow_uid, route_revision, role)
);
CREATE TABLE IF NOT EXISTS route_acks (
    flow_uid TEXT NOT NULL,
    route_revision INTEGER NOT NULL,
    role TEXT NOT NULL,
    kind TEXT NOT NULL,
    domain_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    acked_mono REAL NOT NULL,
    PRIMARY KEY (flow_uid, route_revision, role, kind)
);
CREATE TABLE IF NOT EXISTS slot_reservations (
    destination_domain TEXT NOT NULL,
    destination_target TEXT NOT NULL,
    flow_uid TEXT NOT NULL,
    route_revision INTEGER NOT NULL,
    reserved_mono REAL NOT NULL,
    PRIMARY KEY (destination_domain, destination_target)
);
CREATE TABLE IF NOT EXISTS board_mappings (
    domain_id TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    provider_scope TEXT NOT NULL,
    managed_uid TEXT NOT NULL,
    external_board_id TEXT NOT NULL,
    PRIMARY KEY (domain_id, resource_id)
);
CREATE TABLE IF NOT EXISTS intent_snapshots (
    flow_uid TEXT PRIMARY KEY,
    generation INTEGER NOT NULL,
    spec_json TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    updated_mono REAL NOT NULL
);
"""

# Migration 1 -> 2. Each statement runs inside one transaction.
_MIGRATE_1_TO_2 = [
    "ALTER TABLE sessions ADD COLUMN last_seen_mono REAL",
    "ALTER TABLE routes ADD COLUMN last_offer_seq INTEGER",
    "ALTER TABLE routes ADD COLUMN last_offer_mono REAL",
    "ALTER TABLE routes ADD COLUMN upper_expiry_mono REAL",
    "ALTER TABLE routes ADD COLUMN confirmed_lower_deadline_mono REAL",
    "ALTER TABLE routes ADD COLUMN retire_reason TEXT",
    "ALTER TABLE routes ADD COLUMN terminal_mono REAL",
    "ALTER TABLE route_acks ADD COLUMN offer_seq INTEGER",
    "ALTER TABLE intent_snapshots ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
    # v1 state names -> v2 lifecycle names.
    "UPDATE routes SET state='offered' WHERE state IN ('offered_destination','offered_source')",
    "UPDATE routes SET state='active' WHERE state IN ('acked_destination','acked_source')",
    "UPDATE routes SET state='retiring' WHERE state='retired'",
    """
    CREATE TABLE offers (
        offer_seq INTEGER PRIMARY KEY AUTOINCREMENT,
        flow_uid TEXT NOT NULL,
        route_revision INTEGER NOT NULL,
        role TEXT NOT NULL,
        session_id TEXT NOT NULL,
        served_mono REAL NOT NULL,
        lease_s INTEGER NOT NULL,
        FOREIGN KEY (flow_uid, route_revision, role)
            REFERENCES routes(flow_uid, route_revision, role)
    )
    """,
    "CREATE INDEX idx_routes_domain_state ON routes(domain_id, state)",
    "CREATE INDEX idx_routes_slot ON routes(destination_domain, destination_target, state)",
    # Duplicate/ambiguous board identities are rejected (fails migration if
    # v1 data already holds duplicates -> rollback, fail closed).
    "CREATE UNIQUE INDEX uq_board_managed ON board_mappings(provider_scope, managed_uid)",
    "CREATE UNIQUE INDEX uq_board_external ON board_mappings(provider_scope, external_board_id)",
]

MIGRATIONS: dict[int, list[str]] = {1: _MIGRATE_1_TO_2}


class Repo:
    """SQL helpers bound to one connection (inside or outside a transaction)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.c = conn

    # -- meta -------------------------------------------------------------
    def get_meta(self, key: str) -> Optional[str]:
        row = self.c.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str) -> None:
        self.c.execute(
            "INSERT INTO schema_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # -- domains / sessions ----------------------------------------------
    def session_row(self, session_id: str) -> Optional[sqlite3.Row]:
        return self.c.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()

    def active_session(self, domain_id: str) -> Optional[sqlite3.Row]:
        return self.c.execute(
            "SELECT * FROM sessions WHERE domain_id=? AND active=1 "
            "ORDER BY opened_mono DESC LIMIT 1",
            (domain_id,),
        ).fetchone()

    def upsert_domain(self, domain_id: str, authid: str, session_id: str,
                      inventory: list[Mapping[str, Any]], now: float) -> None:
        self.c.execute(
            """
            INSERT INTO domains(domain_id, authid, last_session_id, last_seen_mono, inventory_json)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(domain_id) DO UPDATE SET
                authid=excluded.authid, last_session_id=excluded.last_session_id,
                last_seen_mono=excluded.last_seen_mono, inventory_json=excluded.inventory_json
            """,
            (domain_id, authid, session_id, now, json.dumps(list(inventory), sort_keys=True)),
        )

    def replace_active_session(self, domain_id: str, authid: str, authrole: str,
                               session_id: str, now: float) -> list[str]:
        """Activate session_id for domain; return the replaced session ids."""
        old = [
            r["session_id"]
            for r in self.c.execute(
                "SELECT session_id FROM sessions WHERE domain_id=? AND active=1 AND session_id!=?",
                (domain_id, session_id),
            )
        ]
        self.c.execute(
            "UPDATE sessions SET active=0, replaced_by=? WHERE domain_id=? AND active=1 AND session_id!=?",
            (session_id, domain_id, session_id),
        )
        self.c.execute(
            """
            INSERT INTO sessions(session_id, domain_id, authid, authrole, opened_mono, active, last_seen_mono)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(session_id) DO UPDATE SET active=1, last_seen_mono=excluded.last_seen_mono
            """,
            (session_id, domain_id, authid, authrole, now, now),
        )
        return old

    def touch_session(self, session_id: str, now: float) -> None:
        self.c.execute("UPDATE sessions SET last_seen_mono=? WHERE session_id=?", (now, session_id))

    def deactivate_all_sessions(self) -> None:
        self.c.execute("UPDATE sessions SET active=0 WHERE active=1")

    def domain_inventory(self, domain_id: str) -> list[dict[str, Any]]:
        row = self.c.execute("SELECT inventory_json FROM domains WHERE domain_id=?", (domain_id,)).fetchone()
        return [] if row is None else list(json.loads(row["inventory_json"]))

    def list_domains(self) -> list[sqlite3.Row]:
        return list(self.c.execute("SELECT * FROM domains ORDER BY domain_id"))

    # -- intents ----------------------------------------------------------
    def upsert_intent(self, flow_uid: str, generation: int, spec: Mapping[str, Any],
                      enabled: bool, now: float) -> None:
        self.c.execute(
            """
            INSERT INTO intent_snapshots(flow_uid, generation, spec_json, deleted, enabled, updated_mono)
            VALUES (?, ?, ?, 0, ?, ?)
            ON CONFLICT(flow_uid) DO UPDATE SET generation=excluded.generation,
                spec_json=excluded.spec_json, deleted=0, enabled=excluded.enabled,
                updated_mono=excluded.updated_mono
            """,
            (flow_uid, generation, json.dumps(dict(spec), sort_keys=True), int(enabled), now),
        )

    def mark_intent_deleted(self, flow_uid: str, now: float) -> None:
        self.c.execute(
            "UPDATE intent_snapshots SET deleted=1, updated_mono=? WHERE flow_uid=?",
            (now, flow_uid),
        )

    def intent(self, flow_uid: str) -> Optional[sqlite3.Row]:
        return self.c.execute("SELECT * FROM intent_snapshots WHERE flow_uid=?", (flow_uid,)).fetchone()

    def intents(self, *, include_deleted: bool = False) -> list[sqlite3.Row]:
        sql = "SELECT * FROM intent_snapshots"
        if not include_deleted:
            sql += " WHERE deleted=0"
        return list(self.c.execute(sql + " ORDER BY flow_uid"))

    # -- routes -----------------------------------------------------------
    def route(self, flow_uid: str, rev: int, role: str) -> Optional[sqlite3.Row]:
        return self.c.execute(
            "SELECT * FROM routes WHERE flow_uid=? AND route_revision=? AND role=?",
            (flow_uid, rev, role),
        ).fetchone()

    def routes_for_flow(self, flow_uid: str, states: tuple[str, ...] = ()) -> list[sqlite3.Row]:
        if states:
            ph = ",".join("?" * len(states))
            return list(self.c.execute(
                f"SELECT * FROM routes WHERE flow_uid=? AND state IN ({ph}) ORDER BY route_revision, role",
                (flow_uid, *states),
            ))
        return list(self.c.execute(
            "SELECT * FROM routes WHERE flow_uid=? ORDER BY route_revision, role", (flow_uid,)
        ))

    def routes_for_domain(self, domain_id: str, states: tuple[str, ...]) -> list[sqlite3.Row]:
        ph = ",".join("?" * len(states))
        return list(self.c.execute(
            f"SELECT * FROM routes WHERE domain_id=? AND state IN ({ph}) "
            "ORDER BY flow_uid, route_revision, role",
            (domain_id, *states),
        ))

    def routes_in_states(self, states: tuple[str, ...]) -> list[sqlite3.Row]:
        ph = ",".join("?" * len(states))
        return list(self.c.execute(f"SELECT * FROM routes WHERE state IN ({ph})", states))

    def effective_routes_on_slot(self, dest_domain: str, dest_target: str) -> list[sqlite3.Row]:
        ph = ",".join("?" * len(EFFECTIVE_STATES))
        return list(self.c.execute(
            f"SELECT * FROM routes WHERE destination_domain=? AND destination_target=? "
            f"AND state IN ({ph})",
            (dest_domain, dest_target, *EFFECTIVE_STATES),
        ))

    def max_revision(self, flow_uid: str) -> int:
        row = self.c.execute(
            "SELECT MAX(route_revision) AS m FROM routes WHERE flow_uid=?", (flow_uid,)
        ).fetchone()
        return 0 if row is None or row["m"] is None else int(row["m"])

    def insert_route(self, r: Mapping[str, Any]) -> None:
        self.c.execute(
            """
            INSERT INTO routes(flow_uid, route_revision, flow_generation, role, domain_id,
                source_domain, source_resource, destination_domain, destination_target,
                schema, lease_seconds, session_id, state, admitted_json, created_mono)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (r["flow_uid"], r["route_revision"], r["flow_generation"], r["role"], r["domain_id"],
             r["source_domain"], r["source_resource"], r["destination_domain"],
             r["destination_target"], r["schema"], r["lease_seconds"], r["session_id"],
             r["state"], r.get("admitted_json"), r["created_mono"]),
        )

    def set_route_state(self, flow_uid: str, rev: int, role: str, state: str,
                        now: float, reason: Optional[str] = None) -> None:
        terminal = now if state in TERMINAL_STATES else None
        self.c.execute(
            """
            UPDATE routes SET state=?, retire_reason=COALESCE(?, retire_reason),
                terminal_mono=COALESCE(?, terminal_mono)
            WHERE flow_uid=? AND route_revision=? AND role=?
            """,
            (state, reason, terminal, flow_uid, rev, role),
        )

    def record_offer(self, row: sqlite3.Row, lease_s: int, now: float, margin: float) -> int:
        cur = self.c.execute(
            "INSERT INTO offers(flow_uid, route_revision, role, session_id, served_mono, lease_s) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (row["flow_uid"], row["route_revision"], row["role"], row["session_id"], now, lease_s),
        )
        seq = int(cur.lastrowid)
        upper = now + lease_s + margin
        self.c.execute(
            """
            UPDATE routes SET last_offer_seq=?, last_offer_mono=?,
                upper_expiry_mono=MAX(COALESCE(upper_expiry_mono, 0), ?)
            WHERE flow_uid=? AND route_revision=? AND role=?
            """,
            (seq, now, upper, row["flow_uid"], row["route_revision"], row["role"]),
        )
        return seq

    def offer(self, offer_seq: int) -> Optional[sqlite3.Row]:
        return self.c.execute("SELECT * FROM offers WHERE offer_seq=?", (offer_seq,)).fetchone()

    def latest_offer(self, flow_uid: str, rev: int, role: str, session_id: str) -> Optional[sqlite3.Row]:
        return self.c.execute(
            "SELECT * FROM offers WHERE flow_uid=? AND route_revision=? AND role=? AND session_id=? "
            "ORDER BY offer_seq DESC LIMIT 1", (flow_uid, rev, role, session_id)).fetchone()

    def confirm_lower_deadline(self, flow_uid: str, rev: int, role: str, lower: float) -> None:
        self.c.execute(
            """
            UPDATE routes SET confirmed_lower_deadline_mono=
                MAX(COALESCE(confirmed_lower_deadline_mono, 0), ?)
            WHERE flow_uid=? AND route_revision=? AND role=?
            """,
            (lower, flow_uid, rev, role),
        )

    def set_upper_expiry(self, flow_uid: str, rev: int, role: str, upper: float) -> None:
        self.c.execute(
            "UPDATE routes SET upper_expiry_mono=? WHERE flow_uid=? AND route_revision=? AND role=?",
            (upper, flow_uid, rev, role),
        )

    def prune_offers(self, older_than_mono: float) -> None:
        self.c.execute(
            """
            DELETE FROM offers WHERE served_mono < ? AND offer_seq NOT IN (
                SELECT last_offer_seq FROM routes WHERE last_offer_seq IS NOT NULL)
            """,
            (older_than_mono,),
        )

    # -- acks -------------------------------------------------------------
    def ack(self, flow_uid: str, rev: int, role: str, kind: str) -> Optional[sqlite3.Row]:
        return self.c.execute(
            "SELECT * FROM route_acks WHERE flow_uid=? AND route_revision=? AND role=? AND kind=?",
            (flow_uid, rev, role, kind),
        ).fetchone()

    def record_ack(self, flow_uid: str, rev: int, role: str, kind: str, domain_id: str,
                   session_id: str, offer_seq: Optional[int], now: float) -> None:
        self.c.execute(
            """
            INSERT INTO route_acks(flow_uid, route_revision, role, kind, domain_id, session_id,
                acked_mono, offer_seq)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(flow_uid, route_revision, role, kind) DO UPDATE SET
                acked_mono=excluded.acked_mono, offer_seq=excluded.offer_seq
            """,
            (flow_uid, rev, role, kind, domain_id, session_id, now, offer_seq),
        )

    # -- slots ------------------------------------------------------------
    def slot(self, dest_domain: str, dest_target: str) -> Optional[sqlite3.Row]:
        return self.c.execute(
            "SELECT * FROM slot_reservations WHERE destination_domain=? AND destination_target=?",
            (dest_domain, dest_target),
        ).fetchone()

    def claim_slot(self, dest_domain: str, dest_target: str, flow_uid: str, rev: int, now: float) -> None:
        self.c.execute(
            """
            INSERT INTO slot_reservations(destination_domain, destination_target, flow_uid,
                route_revision, reserved_mono)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(destination_domain, destination_target) DO UPDATE SET
                route_revision=excluded.route_revision, reserved_mono=excluded.reserved_mono
            WHERE slot_reservations.flow_uid = excluded.flow_uid
            """,
            (dest_domain, dest_target, flow_uid, rev, now),
        )

    def release_slots_of_flow(self, flow_uid: str) -> None:
        self.c.execute("DELETE FROM slot_reservations WHERE flow_uid=?", (flow_uid,))

    # -- board mappings ---------------------------------------------------
    def board_mapping(self, domain_id: str, resource_id: str) -> Optional[sqlite3.Row]:
        return self.c.execute(
            "SELECT * FROM board_mappings WHERE domain_id=? AND resource_id=?",
            (domain_id, resource_id),
        ).fetchone()

    def board_mappings(self) -> list[sqlite3.Row]:
        return list(self.c.execute("SELECT * FROM board_mappings ORDER BY domain_id, resource_id"))

    def upsert_board_mapping(self, m: Mapping[str, Any]) -> None:
        self.c.execute(
            """
            INSERT INTO board_mappings(domain_id, resource_id, provider_scope, managed_uid, external_board_id)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(domain_id, resource_id) DO UPDATE SET
                provider_scope=excluded.provider_scope, managed_uid=excluded.managed_uid,
                external_board_id=excluded.external_board_id
            """,
            (m["domain_id"], m["resource_id"], m["provider_scope"], m["managed_uid"],
             m["external_board_id"]),
        )

    def delete_board_mapping(self, domain_id: str, resource_id: str) -> None:
        self.c.execute(
            "DELETE FROM board_mappings WHERE domain_id=? AND resource_id=?", (domain_id, resource_id)
        )


@dataclass
class SqliteStore:
    path: Path
    create_if_missing: bool = False
    _conn: Optional[sqlite3.Connection] = None
    _lock_fd: Optional[int] = None
    _fail_closed: bool = False
    _fail_reason: str = ""
    migrate_hook: Optional[Callable[[int], None]] = field(default=None, repr=False)

    # -- lifecycle --------------------------------------------------------
    def open(self) -> None:
        try:
            exists = self.path.exists()
            if not exists and not self.create_if_missing:
                raise FailClosedError(
                    f"coordinator database missing at {self.path}; refusing to start "
                    "with empty state (initialize explicitly)"
                )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._acquire_writer_lock()
            self._conn = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = FULL")
            if exists:
                self._integrity_check()
            self._migrate()
            self._fail_closed = False
            self._fail_reason = ""
        except FailClosedError as exc:
            self._mark_fail_closed(str(exc))
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed on any open error
            self._mark_fail_closed(f"open failed: {exc}")
            raise FailClosedError(self._fail_reason) from exc

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        self._release_writer_lock()

    @property
    def fail_closed(self) -> bool:
        return self._fail_closed

    def _acquire_writer_lock(self) -> None:
        lock_path = str(self.path) + ".writer.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise FailClosedError("another coordinator writer holds the database lock") from exc
        self._lock_fd = fd

    def _release_writer_lock(self) -> None:
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(self._lock_fd)
                self._lock_fd = None

    def _integrity_check(self) -> None:
        assert self._conn is not None
        rows = [r[0] for r in self._conn.execute("PRAGMA quick_check")]
        if rows != ["ok"]:
            raise FailClosedError(f"integrity check failed: {rows[:3]}")
        if self._conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise FailClosedError("foreign key check failed")

    def _mark_fail_closed(self, reason: str) -> None:
        self._fail_closed = True
        self._fail_reason = reason
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None
        self._release_writer_lock()

    def ensure_writable(self) -> sqlite3.Connection:
        if self._fail_closed or self._conn is None:
            raise FailClosedError(self._fail_reason or "SQLite store unavailable (fail-closed)")
        return self._conn

    # -- access -----------------------------------------------------------
    @contextmanager
    def transaction(self) -> Iterator[Repo]:
        conn = self.ensure_writable()
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.DatabaseError as exc:
            self._mark_fail_closed(f"begin failed: {exc}")
            raise FailClosedError(self._fail_reason) from exc
        try:
            yield Repo(conn)
            conn.execute("COMMIT")
        except BaseException as exc:
            try:
                conn.execute("ROLLBACK")
            except Exception as rb_exc:  # noqa: BLE001
                self._mark_fail_closed(f"rollback failed: {rb_exc} after {exc}")
                raise FailClosedError(self._fail_reason) from exc
            if isinstance(exc, sqlite3.IntegrityError):
                raise StoreConflictError(str(exc)) from exc
            if isinstance(exc, sqlite3.DatabaseError):
                self._mark_fail_closed(f"database error: {exc}")
                raise FailClosedError(self._fail_reason) from exc
            raise

    @contextmanager
    def read(self) -> Iterator[Repo]:
        conn = self.ensure_writable()
        try:
            yield Repo(conn)
        except sqlite3.IntegrityError:
            raise
        except sqlite3.DatabaseError as exc:
            self._mark_fail_closed(f"database error on read: {exc}")
            raise FailClosedError(self._fail_reason) from exc

    # -- migrations -------------------------------------------------------
    def schema_version(self) -> int:
        with self.read() as r:
            v = r.get_meta("schema_version")
        return 0 if v is None else int(v)

    def _migrate(self) -> None:
        assert self._conn is not None
        conn = self._conn
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_meta'"
        ).fetchone()
        version = 0
        if has_meta:
            row = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
            version = 0 if row is None else int(row["value"])
        if version == 0:
            if conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] > (1 if has_meta else 0):
                raise FailClosedError("database has tables but no schema_version; refusing to guess")
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _split_sql(_SCHEMA_V1):
                    conn.execute(stmt)
                conn.execute("INSERT INTO schema_meta(key, value) VALUES ('schema_version', '1')")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            version = 1
        if version > SCHEMA_VERSION:
            raise FailClosedError(f"unsupported schema_version={version}, expected<={SCHEMA_VERSION}")
        while version < SCHEMA_VERSION:
            steps = MIGRATIONS.get(version)
            if steps is None:
                raise FailClosedError(f"no migration from schema_version={version}")
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in steps:
                    conn.execute(stmt)
                if self.migrate_hook is not None:
                    self.migrate_hook(version)
                conn.execute(
                    "UPDATE schema_meta SET value=? WHERE key='schema_version'", (str(version + 1),)
                )
                conn.execute("COMMIT")
            except Exception as exc:
                conn.execute("ROLLBACK")
                raise FailClosedError(
                    f"migration {version}->{version + 1} failed and was rolled back: {exc}"
                ) from exc
            version += 1


def _split_sql(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]
