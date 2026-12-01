"""SQLite storage.

Every state change runs inside `Database.write()`, a `BEGIN IMMEDIATE` transaction. SQLite takes
its write lock at BEGIN, so a transaction that re-reads a task and checks preconditions can't be
interleaved with another writer. That is what makes "engine answer vs. operator action" races
resolve to exactly one recorded outcome.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS contributors (
    id          INTEGER PRIMARY KEY,
    name        TEXT    NOT NULL,
    expertise   TEXT    NOT NULL,             -- JSON array of area keys
    capacity    INTEGER NOT NULL DEFAULT 1,   -- max concurrent active assignments
    available   INTEGER NOT NULL DEFAULT 1,
    created_at  REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id                  INTEGER PRIMARY KEY,
    title               TEXT    NOT NULL,
    description         TEXT    NOT NULL DEFAULT '',
    expertise           TEXT    NOT NULL,
    priority            TEXT    NOT NULL CHECK (priority IN ('urgent','high','normal','low')),
    status              TEXT    NOT NULL CHECK (status IN ('draft','routing','needs_attention','offered',
                                                         'accepted','in_progress','completed','cancelled')),
    attention_reason    TEXT,
    scenario            TEXT    NOT NULL DEFAULT 'random',  -- simulated engine behaviour (demo aid)
    round               INTEGER NOT NULL DEFAULT 0,         -- current / most recent routing round
    round_overdue_noted INTEGER NOT NULL DEFAULT 0,
    round_stalled_noted INTEGER NOT NULL DEFAULT 0,
    version             INTEGER NOT NULL DEFAULT 1,         -- bumps on every status/assignee change
    created_at          REAL    NOT NULL,
    updated_at          REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS routing_requests (
    id                     INTEGER PRIMARY KEY,
    task_id                INTEGER NOT NULL REFERENCES tasks(id),
    round                  INTEGER NOT NULL,
    trigger                TEXT    NOT NULL CHECK (trigger IN ('submit','auto_retry','operator_retry')),
    status                 TEXT    NOT NULL CHECK (status IN ('pending','answered','abandoned')),
    sent_at                REAL    NOT NULL,
    eligible               TEXT    NOT NULL,  -- JSON snapshot sent to the engine
    excluded               TEXT    NOT NULL,  -- JSON: who was left out and why
    abandoned_at           REAL,
    abandon_reason         TEXT,
    answered_at            REAL,              -- set for on-time and late answers alike
    outcome                TEXT CHECK (outcome IN ('match','no_match')),
    outcome_contributor_id INTEGER REFERENCES contributors(id),
    handling               TEXT CHECK (handling IN ('applied','rejected','ignored_late')),
    handling_note          TEXT
);
CREATE INDEX IF NOT EXISTS routing_requests_task ON routing_requests(task_id, round);
CREATE INDEX IF NOT EXISTS routing_requests_status ON routing_requests(status);

CREATE TABLE IF NOT EXISTS assignments (
    id                 INTEGER PRIMARY KEY,
    task_id            INTEGER NOT NULL REFERENCES tasks(id),
    contributor_id     INTEGER NOT NULL REFERENCES contributors(id),
    source             TEXT    NOT NULL CHECK (source IN ('engine','operator')),
    routing_request_id INTEGER REFERENCES routing_requests(id),
    status             TEXT    NOT NULL CHECK (status IN ('offered','accepted','in_progress','completed',
                                                          'declined','failed','withdrawn')),
    offered_at         REAL    NOT NULL,
    responded_at       REAL,
    started_at         REAL,
    ended_at           REAL,
    end_reason         TEXT
);
-- The "at most one active assignee per task" rule, enforced by the database itself.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_assignment_per_task
    ON assignments(task_id) WHERE status IN ('offered','accepted','in_progress');
CREATE INDEX IF NOT EXISTS assignments_contributor ON assignments(contributor_id, status);

CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY,
    ts       REAL    NOT NULL,
    task_id  INTEGER REFERENCES tasks(id),
    actor    TEXT    NOT NULL CHECK (actor IN ('operator','engine','contributor','system')),
    type     TEXT    NOT NULL,
    message  TEXT    NOT NULL,
    data     TEXT
);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id, id);

-- Owned by the simulated engine: its own record of what it will answer and when.
-- In a real deployment this state would live inside the external engine, not in our database.
CREATE TABLE IF NOT EXISTS engine_jobs (
    request_id     INTEGER PRIMARY KEY,
    token          TEXT    NOT NULL,
    task_id        INTEGER NOT NULL,
    scenario       TEXT    NOT NULL,
    plan           TEXT    NOT NULL CHECK (plan IN ('match','no_match','hang')),
    contributor_id INTEGER,
    due_at         REAL,            -- NULL = never answers
    delivered_at   REAL,
    created_at     REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

TABLES = ["events", "assignments", "routing_requests", "engine_jobs", "tasks", "contributors", "meta"]


class Database:
    """One SQLite connection per thread; explicit transactions only."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, isolation_level=None, timeout=10, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
            with self._lock:
                self._all.append(conn)
        return conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        if conn.in_transaction:
            raise RuntimeError("nested write transaction")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """A consistent snapshot for multi-query reads."""
        conn = self._conn()
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            conn.execute("COMMIT")

    def init_schema(self) -> None:
        self._conn().executescript(SCHEMA)

    def drop_all(self) -> None:
        conn = self._conn()
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            for table in TABLES:
                conn.execute(f"DROP TABLE IF EXISTS {table}")
        finally:
            conn.execute("PRAGMA foreign_keys=ON")

    def is_empty(self) -> bool:
        row = self._conn().execute("SELECT COUNT(*) FROM contributors").fetchone()
        return row[0] == 0

    def close(self) -> None:
        with self._lock:
            for conn in self._all:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._all.clear()
        self._local = threading.local()
