"""Job store: creation, state transitions and recovery after a restart."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from .storage.db import Database, utcnow_iso

PENDING, RESERVED, RUNNING, VALIDATING = "PENDING", "RESERVED", "RUNNING", "VALIDATING"
SUCCESS, FAILED, QUARANTINED, SKIPPED = "SUCCESS", "FAILED", "QUARANTINED", "SKIPPED"
ACTIVE_STATES = (PENDING, RESERVED, RUNNING, VALIDATING)
FINAL_STATES = (SUCCESS, FAILED, QUARANTINED, SKIPPED)


class JobStore:
    def __init__(self, db: Database):
        self.db = db

    # ---- creation ------------------------------------------------------------
    def enqueue(self, slot_key: str, report_id: str, view: str, slot_time: datetime,
                priority: int, manual: bool = False) -> Optional[int]:
        """Insert a job if its slot key is new. Returns the id, or None if it already exists."""
        now = utcnow_iso()
        try:
            return self.db.execute(
                "INSERT INTO jobs(slot_key, report_id, view, slot_time, priority, manual, state, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (slot_key, report_id, view, slot_time.isoformat(), priority, int(manual), PENDING, now, now))
        except sqlite3.IntegrityError:
            return None

    def get(self, job_id: int) -> Optional[sqlite3.Row]:
        return self.db.one("SELECT * FROM jobs WHERE id=?", (job_id,))

    # ---- picking -------------------------------------------------------------
    def next_pending(self, now_utc: Optional[datetime] = None,
                     exclude_reports: tuple[str, ...] = (), manual_only: bool = False) -> Optional[sqlite3.Row]:
        now = (now_utc or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        params: list = [PENDING, now]
        extra = " AND manual=1" if manual_only else ""
        if exclude_reports:
            extra += f" AND report_id NOT IN ({','.join('?' * len(exclude_reports))})"
            params.extend(exclude_reports)
        return self.db.one(
            "SELECT * FROM jobs WHERE state=? AND (next_attempt_at IS NULL OR next_attempt_at<=?)" + extra +
            " ORDER BY manual DESC, priority ASC, slot_time ASC, id ASC LIMIT 1", tuple(params))

    # ---- transitions ---------------------------------------------------------
    def set_state(self, job_id: int, state: str, **fields) -> None:
        cols = ["state=?", "updated_at=?"]
        vals: list = [state, utcnow_iso()]
        for k, v in fields.items():
            cols.append(f"{k}=?")
            vals.append(v)
        vals.append(job_id)
        self.db.execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", tuple(vals))

    def mark_clicked(self, job_id: int) -> None:
        self.db.execute("UPDATE jobs SET clicked_at=?, updated_at=? WHERE id=?", (utcnow_iso(), utcnow_iso(), job_id))

    def schedule_retry(self, job_id: int, delay_seconds: int, error: str) -> None:
        at = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat(timespec="seconds")
        self.set_state(job_id, PENDING, next_attempt_at=at, last_error=error[:1000],
                       clicked_at=None, reservation_id=None)

    def supersede_stale(self, report_id: str, view: str, newer_slot: datetime) -> int:
        """Missed-slot policy: an older pending slot is skipped once a newer one is due."""
        cur_rows = self.db.query(
            "SELECT id FROM jobs WHERE report_id=? AND view=? AND state=? AND manual=0 AND slot_time<?",
            (report_id, view, PENDING, newer_slot.isoformat()))
        for r in cur_rows:
            self.set_state(r["id"], SKIPPED, reason="superseded by a newer slot")
        return len(cur_rows)

    def skip_pending_for_report(self, report_id: str, reason: str) -> int:
        rows = self.db.query("SELECT id FROM jobs WHERE report_id=? AND state=?", (report_id, PENDING))
        for r in rows:
            self.set_state(r["id"], SKIPPED, reason=reason)
        return len(rows)

    def interrupted(self) -> list[sqlite3.Row]:
        return self.db.query(
            f"SELECT * FROM jobs WHERE state IN ({','.join('?' * 3)})", (RESERVED, RUNNING, VALIDATING))

    # ---- reporting -----------------------------------------------------------
    def counts_since(self, since_utc_iso: str) -> dict[str, int]:
        rows = self.db.query("SELECT state, COUNT(*) n FROM jobs WHERE updated_at>=? GROUP BY state", (since_utc_iso,))
        return {r["state"]: r["n"] for r in rows}

    def recent(self, limit: int = 50, states: Optional[tuple[str, ...]] = None) -> list[sqlite3.Row]:
        if states:
            return self.db.query(
                f"SELECT * FROM jobs WHERE state IN ({','.join('?' * len(states))}) ORDER BY updated_at DESC, id DESC LIMIT ?",
                (*states, limit))
        return self.db.query("SELECT * FROM jobs ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,))
