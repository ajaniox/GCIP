"""Slot-based scheduling.

A *slot* is one scheduled moment for one report, e.g. 10:15 ET. Each report view
in a slot becomes one job with a unique slot key, so a slot that has succeeded
can never run again.

Missed-slot policy: only the most recent due slot of each report is collected.
Older missed slots are not replayed, because stale intraday snapshots would only
waste the download allowance.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from .config import Report, Schedule, WEEKDAYS
from .market_calendar import MarketCalendar, REGULAR_CLOSE

DEFAULT_MAX_DELAY_MINUTES = 720  # fixed-time slots may still run up to 12 hours late

# Whether text captures and screenshots use a download (settings: quota.text_counts,
# quota.screenshot_counts). Set by the service at start-up.
_COUNTS = {"text": False, "png": False}


def configure_costs(text_counts: bool, screenshot_counts: bool) -> None:
    _COUNTS["text"], _COUNTS["png"] = bool(text_counts), bool(screenshot_counts)


def collection_cost(report: Report) -> int:
    """Downloads one collection of one view uses: 1 for a CSV download (or a text /
    screenshot capture when those count), otherwise 0."""
    m = set(report.methods)
    return 1 if "csv" in m or ("text" in m and _COUNTS["text"]) or ("png" in m and _COUNTS["png"]) else 0


def slot_key(report_id: str, view: str, slot_time: datetime) -> str:
    return f"{report_id}|{view}|{slot_time.strftime('%Y-%m-%dT%H:%M')}"


def month_day_matches(schedule: Schedule, d: date) -> bool:
    if not schedule.month_days:
        return True
    last = (date(d.year + (d.month == 12), d.month % 12 + 1, 1) - timedelta(days=1)).day
    return d.day in schedule.month_days or (-1 in schedule.month_days and d.day == last)


def day_matches(schedule: Schedule, d: date, cal: MarketCalendar) -> bool:
    if schedule.manual or not month_day_matches(schedule, d):
        return False
    if schedule.days == "trading":
        return cal.is_trading_day(d)
    if schedule.days == "weekdays":
        return d.weekday() < 5
    if schedule.days == "daily":
        return True
    return WEEKDAYS[d.weekday()] in schedule.days


def slots_for_day(schedule: Schedule, d: date, cal: MarketCalendar) -> list[datetime]:
    """All slot times (aware, exchange timezone) for one calendar day."""
    if not day_matches(schedule, d, cal):
        return []
    tz = cal.tz
    out: list[datetime] = []

    if schedule.interval_minutes:
        start_t, end_t = schedule.window_times
        start = datetime.combine(d, start_t, tz)
        # A window that ends before it starts runs into the next day (overnight).
        end = datetime.combine(d + timedelta(days=1) if schedule.window_crosses_midnight else d, end_t, tz)
        # On early-close days, shift the end of the window by the same amount.
        if schedule.days == "trading" and cal.is_early_close(d) and not schedule.window_crosses_midnight:
            close = cal.session_close(d)
            regular_close = datetime.combine(d, REGULAR_CLOSE, tz)
            end = min(end, close + (end - regular_close)) if end > regular_close else min(end, close)
        step = timedelta(minutes=schedule.interval_minutes)
        t = start
        while t <= end:
            out.append(t)
            t += step
    elif schedule.post_close_minutes is not None:
        close = cal.session_close(d)
        if close is None:
            close = datetime.combine(d, REGULAR_CLOSE, tz)
        out.append(close + timedelta(minutes=schedule.post_close_minutes))
    else:
        from .config import parse_hhmm
        out = sorted(datetime.combine(d, parse_hhmm(t), tz) for t in schedule.at_times())
    return out


def max_delay(schedule: Schedule) -> timedelta:
    if schedule.max_delay_minutes is not None:
        return timedelta(minutes=schedule.max_delay_minutes)
    if schedule.interval_minutes:
        return timedelta(minutes=schedule.interval_minutes)
    return timedelta(minutes=DEFAULT_MAX_DELAY_MINUTES)


def latest_due_slot(report: Report, now: datetime, cal: MarketCalendar) -> Optional[datetime]:
    """The most recent slot at or before `now` that is still within its allowed delay."""
    now = now.astimezone(cal.tz)
    limit = max_delay(report.schedule)
    # Look at today and yesterday (a post-close slot or a late start can cross midnight).
    candidates: list[datetime] = []
    for d in (now.date() - timedelta(days=1), now.date()):
        candidates.extend(s for s in slots_for_day(report.schedule, d, cal) if s <= now)
    if not candidates:
        return None
    latest = max(candidates)
    if now - latest > limit:
        return None
    return latest


def next_slot(report: Report, now: datetime, cal: MarketCalendar, horizon_days: int = 10) -> Optional[datetime]:
    now = now.astimezone(cal.tz)
    for i in range(horizon_days):
        d = now.date() + timedelta(days=i)
        for s in slots_for_day(report.schedule, d, cal):
            if s > now:
                return s
    return None


def due_jobs(reports: Iterable[Report], now: datetime, cal: MarketCalendar) -> list[dict]:
    """Jobs (one per active report view) whose latest slot is due now."""
    jobs = []
    for r in reports:
        if not r.active:
            continue
        s = latest_due_slot(r, now, cal)
        if s is None:
            continue
        for v in r.views:
            jobs.append({
                "slot_key": slot_key(r.id, v, s),
                "report_id": r.id,
                "view": v,
                "slot_time": s,
                "priority": r.priority,
            })
    return jobs


# --------------------------------------------------------------------------
# Budget planner
# --------------------------------------------------------------------------
def plan_day(reports: Iterable[Report], d: date, cal: MarketCalendar) -> list[dict]:
    """Projected downloads per report for one day."""
    rows = []
    for r in reports:
        slots = slots_for_day(r.schedule, d, cal) if r.active else []
        rows.append({
            "report_id": r.id,
            "name": r.name,
            "priority": r.priority,
            "views": len(r.views),
            "schedule": r.schedule.describe(),
            "active": r.active,
            "slots": len(slots),
            "collections": len(slots) * len(r.views),
            "downloads": len(slots) * len(r.views) * collection_cost(r),
        })
    return rows


def remaining_demand(reports: Iterable[Report], now: datetime, cal: MarketCalendar,
                     max_priority: int, until: Optional[datetime] = None) -> int:
    """Downloads still scheduled after `now` today (up to `until`) for reports with
    priority <= max_priority. Used to protect higher-priority reports when budget is short."""
    now = now.astimezone(cal.tz)
    end = until or datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), cal.tz)
    total = 0
    for r in reports:
        if not r.active or r.priority > max_priority:
            continue
        for s in slots_for_day(r.schedule, now.date(), cal):
            if now < s < end:
                total += len(r.views) * collection_cost(r)
    return total
