"""NYSE trading calendar (holidays and early closes) in exchange local time."""
from __future__ import annotations

from datetime import date, datetime, time
from functools import lru_cache
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd
import exchange_calendars as xcals

REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)


class MarketCalendar:
    def __init__(self, tz: str = "America/New_York", exchange: str = "XNYS"):
        self.tz = ZoneInfo(tz)
        self._cal = xcals.get_calendar(exchange)

    @lru_cache(maxsize=512)
    def is_trading_day(self, d: date) -> bool:
        ts = pd.Timestamp(d)
        if ts < self._cal.first_session or ts > self._cal.last_session:
            # Outside the calendar's range: assume weekdays trade.
            return d.weekday() < 5
        return bool(self._cal.is_session(ts))

    @lru_cache(maxsize=512)
    def session_close(self, d: date) -> Optional[datetime]:
        """Actual close time (handles early closes) as an aware datetime, or None if no session."""
        if not self.is_trading_day(d):
            return None
        ts = pd.Timestamp(d)
        try:
            close_utc = self._cal.session_close(ts)
        except Exception:
            return datetime.combine(d, REGULAR_CLOSE, self.tz)
        return close_utc.to_pydatetime().astimezone(self.tz)

    @lru_cache(maxsize=512)
    def session_open(self, d: date) -> Optional[datetime]:
        if not self.is_trading_day(d):
            return None
        ts = pd.Timestamp(d)
        try:
            open_utc = self._cal.session_open(ts)
        except Exception:
            return datetime.combine(d, REGULAR_OPEN, self.tz)
        return open_utc.to_pydatetime().astimezone(self.tz)

    def is_early_close(self, d: date) -> bool:
        c = self.session_close(d)
        return c is not None and c.timetz().replace(tzinfo=None) < REGULAR_CLOSE

    def next_trading_day(self, d: date) -> date:
        from datetime import timedelta
        n = d + timedelta(days=1)
        while not self.is_trading_day(n):
            n += timedelta(days=1)
        return n
