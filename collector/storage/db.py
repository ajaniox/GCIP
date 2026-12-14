"""SQLite state store: the single source of truth for jobs, quota, files and events."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_key        TEXT NOT NULL UNIQUE,
    report_id       TEXT NOT NULL,
    view            TEXT NOT NULL,
    slot_time       TEXT NOT NULL,          -- ISO, exchange timezone
    priority        INTEGER NOT NULL DEFAULT 3,
    manual          INTEGER NOT NULL DEFAULT 0,
    state           TEXT NOT NULL,          -- PENDING RESERVED RUNNING VALIDATING SUCCESS FAILED QUARANTINED SKIPPED
    reason          TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    clicked_at      TEXT,                   -- set when the download button was clicked
    reservation_id  INTEGER,
    file_path       TEXT,
    last_error      TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_state ON jobs(state, priority, slot_time);

-- Copies to extra destinations (OneDrive, external drive) that failed and are retried later.
CREATE TABLE IF NOT EXISTS copy_pending (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    dest        TEXT NOT NULL UNIQUE,
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_report ON jobs(report_id, view, slot_time);

CREATE TABLE IF NOT EXISTS quota_ledger (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    quota_day    TEXT NOT NULL,
    job_id       INTEGER,
    manual       INTEGER NOT NULL DEFAULT 0,
    reserved_at  TEXT NOT NULL,
    outcome      TEXT NOT NULL,             -- reserved | confirmed | released | uncertain
    resolved_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_quota_day ON quota_ledger(quota_day, outcome);

CREATE TABLE IF NOT EXISTS catalog (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id           INTEGER,
    report_id        TEXT NOT NULL,
    report_name      TEXT,
    asset_class      TEXT NOT NULL,
    view             TEXT NOT NULL,
    slot_time        TEXT,
    downloaded_at    TEXT NOT NULL,
    file_path        TEXT NOT NULL UNIQUE,
    sidecar_path     TEXT,
    file_size_bytes  INTEGER,
    row_count        INTEGER,
    sha256           TEXT,
    schema_signature TEXT,
    identical_to_previous INTEGER NOT NULL DEFAULT 0,
    schema_changed   INTEGER NOT NULL DEFAULT 0,
    source_url       TEXT
);
CREATE INDEX IF NOT EXISTS ix_catalog_report ON catalog(report_id, view, downloaded_at);

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    time      TEXT NOT NULL,
    level     TEXT NOT NULL,                -- info | warning | error | attention
    component TEXT NOT NULL,
    message   TEXT NOT NULL,
    job_id    INTEGER,
    data      TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_time ON events(time);

CREATE TABLE IF NOT EXISTS runtime_state (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS schemas (
    report_id  TEXT NOT NULL,
    view       TEXT NOT NULL,
    signature  TEXT NOT NULL,
    columns    TEXT NOT NULL,               -- JSON list
    first_seen TEXT NOT NULL,
    accepted   INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (report_id, view, signature)
);

-- Instruments found through symbol search (scope 3).
CREATE TABLE IF NOT EXISTS symbols (
    symbol       TEXT PRIMARY KEY,          -- Barchart's symbol, e.g. SPY, $VIX, ESZ26, ^EURUSD
    name         TEXT,
    asset_type   TEXT,                      -- stock | etf | index | future | forex | crypto
    asset_path   TEXT,                      -- URL prefix, e.g. etfs-funds
    pages        TEXT,                      -- JSON list of the symbol's sub-pages on Barchart
    resolved_at  TEXT NOT NULL
);

-- One template collected for one symbol, with its own schedule (scope 3, 6, 7).
CREATE TABLE IF NOT EXISTS targets (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id  TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    params       TEXT NOT NULL DEFAULT '{}', -- JSON, e.g. {"expiration": "weekly", "moneyness": "20"}
    schedule     TEXT,                       -- JSON; NULL = the template's default
    views        TEXT,                       -- JSON list; NULL = the template's views
    methods      TEXT,                       -- JSON list; NULL = the template's methods
    priority     INTEGER,
    enabled      INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL,
    UNIQUE (template_id, symbol, params)
);

CREATE TABLE IF NOT EXISTS watchlists (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL UNIQUE,
    enabled      INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist_members (
    watchlist_id INTEGER NOT NULL,
    symbol       TEXT NOT NULL,
    enabled      INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (watchlist_id, symbol)
);
-- Templates applied to every member of a watchlist.
CREATE TABLE IF NOT EXISTS watchlist_templates (
    watchlist_id INTEGER NOT NULL,
    template_id  TEXT NOT NULL,
    params       TEXT NOT NULL DEFAULT '{}',
    schedule     TEXT,
    priority     INTEGER,
    enabled      INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (watchlist_id, template_id, params)
);

CREATE TABLE IF NOT EXISTS report_health (
    report_id            TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    paused_until         TEXT,
    last_success_at      TEXT,
    last_error           TEXT
);
"""


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thin wrapper around sqlite3. Each thread gets its own connection."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        with self.connect() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    # Columns added after the first release; added to existing databases on start.
    MIGRATIONS = [
        ("catalog", "symbol", "TEXT"),
        ("catalog", "files", "TEXT"),        # JSON list of every file of the capture (csv/json/png)
        ("catalog", "methods", "TEXT"),
    ]

    def _migrate(self, c: sqlite3.Connection) -> None:
        for table, column, typ in self.MIGRATIONS:
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {typ}")

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        yield self._conn()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE: takes the write lock up front, so check-then-write is atomic."""
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # ---- convenience -----------------------------------------------------
    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self.connect() as c:
            return c.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        with self.connect() as c:
            return c.execute(sql, params).fetchone()

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self.connect() as c:
            cur = c.execute(sql, params)
            return cur.lastrowid

    # ---- runtime state ---------------------------------------------------
    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM runtime_state WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_state(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO runtime_state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value, default=str)),
        )

    # ---- events ----------------------------------------------------------
    def log_event(self, level: str, component: str, message: str,
                  job_id: Optional[int] = None, data: Optional[dict] = None) -> None:
        self.execute(
            "INSERT INTO events(time, level, component, message, job_id, data) VALUES(?,?,?,?,?,?)",
            (utcnow_iso(), level, component, message, job_id, json.dumps(data, default=str) if data else None),
        )
