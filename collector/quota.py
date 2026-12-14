"""Quota guard: protects the daily Barchart download allowance.

Rules
-----
* A download is *reserved* before the browser clicks. Check and reserve happen in
  one BEGIN IMMEDIATE transaction, so nothing can exceed the cap.
* After the click the reservation is *confirmed*; if the job stops before clicking
  it is *released*.
* If the process dies after the click, the reservation becomes *uncertain* and
  stays counted. Over-counting is safe; under-counting is not.
* Scheduled work may use `daily_cap - safety_reserve`. Manual downloads may use
  the full cap.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from .config import QuotaSettings, parse_hhmm
from .storage.db import Database, utcnow_iso

COUNTED = ("reserved", "confirmed", "uncertain")


class QuotaExhausted(Exception):
    pass


@dataclass
class QuotaStatus:
    quota_day: str
    cap: int
    safety_reserve: int
    used: int              # confirmed + uncertain + currently reserved
    confirmed: int
    reserved: int
    uncertain: int

    @property
    def remaining(self) -> int:
        return max(0, self.cap - self.used)

    @property
    def remaining_scheduled(self) -> int:
        return max(0, self.cap - self.safety_reserve - self.used)

    def as_dict(self) -> dict:
        return {**self.__dict__, "remaining": self.remaining, "remaining_scheduled": self.remaining_scheduled}


class QuotaGuard:
    def __init__(self, db: Database, settings: QuotaSettings, tz: str = "America/New_York"):
        self.db = db
        self.s = settings
        self.tz = ZoneInfo(tz)
        self.reset_time = parse_hhmm(settings.reset_time)

    def quota_day(self, now: Optional[datetime] = None) -> str:
        """The allowance day `now` belongs to, given the configured reset time."""
        now = (now or datetime.now(self.tz)).astimezone(self.tz)
        d = now.date()
        if now.time() < self.reset_time:
            d = d - timedelta(days=1)
        return d.isoformat()

    def status(self, now: Optional[datetime] = None) -> QuotaStatus:
        day = self.quota_day(now)
        rows = self.db.query(
            "SELECT outcome, COUNT(*) n FROM quota_ledger WHERE quota_day=? GROUP BY outcome", (day,))
        counts = {r["outcome"]: r["n"] for r in rows}
        used = sum(counts.get(k, 0) for k in COUNTED)
        return QuotaStatus(day, self.s.daily_cap, self.s.safety_reserve, used,
                           counts.get("confirmed", 0), counts.get("reserved", 0), counts.get("uncertain", 0))

    def reserve(self, job_id: Optional[int], manual: bool = False,
                keep_free: int = 0, now: Optional[datetime] = None) -> int:
        """Reserve one download. `keep_free` leaves room for higher-priority work.
        Returns the reservation id or raises QuotaExhausted."""
        day = self.quota_day(now)
        limit = self.s.daily_cap if manual else self.s.daily_cap - self.s.safety_reserve
        with self.db.transaction() as c:
            used = c.execute(
                f"SELECT COUNT(*) FROM quota_ledger WHERE quota_day=? AND outcome IN ({','.join('?'*len(COUNTED))})",
                (day, *COUNTED)).fetchone()[0]
            if used + 1 + (0 if manual else keep_free) > limit:
                raise QuotaExhausted(
                    f"daily allowance: {used} used of {self.s.daily_cap}"
                    + ("" if manual else f" (safety reserve {self.s.safety_reserve}, kept free {keep_free})"))
            cur = c.execute(
                "INSERT INTO quota_ledger(quota_day, job_id, manual, reserved_at, outcome) VALUES(?,?,?,?, 'reserved')",
                (day, job_id, int(manual), utcnow_iso()))
            return cur.lastrowid

    def _resolve(self, reservation_id: int, outcome: str) -> None:
        self.db.execute(
            "UPDATE quota_ledger SET outcome=?, resolved_at=? WHERE id=? AND outcome IN ('reserved','uncertain')",
            (outcome, utcnow_iso(), reservation_id))

    def confirm(self, reservation_id: int) -> None:
        self._resolve(reservation_id, "confirmed")

    def release(self, reservation_id: int) -> None:
        """Only valid when the download button was never clicked."""
        self.db.execute(
            "UPDATE quota_ledger SET outcome='released', resolved_at=? WHERE id=? AND outcome='reserved'",
            (utcnow_iso(), reservation_id))

    def mark_uncertain(self, reservation_id: int) -> None:
        self.db.execute(
            "UPDATE quota_ledger SET outcome='uncertain', resolved_at=? WHERE id=? AND outcome='reserved'",
            (utcnow_iso(), reservation_id))
