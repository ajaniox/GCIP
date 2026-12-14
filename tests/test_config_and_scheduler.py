from datetime import date, datetime

import pytest

from collector.config import ConfigError, Register, Report, load_register, load_settings, save_register
from collector.market_calendar import MarketCalendar
from collector.scheduler import (due_jobs, latest_due_slot, next_slot, plan_day, remaining_demand, slot_key,
                                 slots_for_day)
from tests.conftest import make_report

CAL = MarketCalendar("America/New_York")
TZ = CAL.tz


# ---------------------------------------------------------------- config
def test_shipped_config_files_are_valid():
    s = load_settings()
    reg = load_register()
    assert s.quota.daily_cap == 250
    assert len({r.id for r in reg.reports}) == len(reg.reports)


@pytest.mark.parametrize("schedule,msg", [
    ({"every": "15m"}, "window"),
    ({"every": "15m", "window": "09:00-09:00"}, "differ"),
    ({"every": "15m", "window": "lunchtime"}, "HH:MM"),
    ({"manual": True, "at": "08:00"}, "exactly one"),
    ({"at": "08:00", "month_days": [32]}, "month_days"),
    ({"at": "8:00", "every": "15m", "window": "09:00-10:00"}, "exactly one"),
    ({"every": "2m", "window": "09:00-10:00"}, "at least 5"),
    ({"at": "25:00"}, "invalid time"),
    ({"at": "08:00", "days": ["funday"]}, "days"),
])
def test_bad_schedules_rejected(schedule, msg):
    with pytest.raises(Exception) as e:
        make_report(schedule=schedule)
    assert msg in str(e.value)


def test_bad_report_fields_rejected():
    with pytest.raises(Exception):
        make_report(url="https://example.com/x")
    with pytest.raises(Exception):
        make_report(views=[])
    with pytest.raises(Exception):
        make_report(id="Bad Id")
    with pytest.raises(Exception):
        Register(reports=[make_report(), make_report()])


def test_register_round_trip(tmp_path):
    reg = Register(reports=[make_report(), make_report(id="b", schedule={"at": ["08:00", "12:00"], "days": ["sat"]})])
    save_register(reg, tmp_path)
    again = load_register(tmp_path)
    assert [r.model_dump() for r in again.reports] == [r.model_dump() for r in reg.reports]
    save_register(again, tmp_path)
    assert list((tmp_path / "backups").glob("reports_*.yaml"))


def test_invalid_yaml_message(tmp_path):
    (tmp_path / "reports.yaml").write_text("- id: x\n  name: y\n", encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        load_register(tmp_path)
    assert "reports.yaml is invalid" in str(e.value)


# ---------------------------------------------------------------- scheduler
def test_interval_slots_on_regular_day():
    r = make_report()
    slots = slots_for_day(r.schedule, date(2026, 12, 1), CAL)
    assert len(slots) == 27
    assert slots[0].strftime("%H:%M") == "09:45" and slots[-1].strftime("%H:%M") == "16:15"


def test_no_slots_on_holiday_and_weekend():
    r = make_report()
    assert slots_for_day(r.schedule, date(2026, 12, 25), CAL) == []   # Christmas
    assert slots_for_day(r.schedule, date(2026, 12, 5), CAL) == []    # Saturday


def test_early_close_shortens_window_and_moves_post_close():
    d = date(2026, 11, 27)  # day after Thanksgiving: 13:00 close
    assert CAL.is_early_close(d)
    slots = slots_for_day(make_report().schedule, d, CAL)
    assert slots[-1].strftime("%H:%M") == "13:15"
    pc = make_report(schedule={"post_close": 30, "days": "trading"})
    assert [s.strftime("%H:%M") for s in slots_for_day(pc.schedule, d, CAL)] == ["13:30"]
    assert [s.strftime("%H:%M") for s in slots_for_day(pc.schedule, date(2026, 12, 1), CAL)] == ["16:30"]


def test_saturday_weekly_schedule():
    r = make_report(schedule={"at": "08:00", "days": ["sat"]})
    assert len(slots_for_day(r.schedule, date(2026, 12, 5), CAL)) == 1
    assert slots_for_day(r.schedule, date(2026, 12, 4), CAL) == []


def test_latest_due_slot_and_missed_policy():
    r = make_report()
    now = datetime(2026, 12, 1, 10, 22, tzinfo=TZ)
    assert latest_due_slot(r, now, CAL).strftime("%H:%M") == "10:15"
    # Before the window: nothing due
    assert latest_due_slot(r, datetime(2026, 12, 1, 9, 30, tzinfo=TZ), CAL) is None
    # Long after the window: last slot is too old to run (interval-based delay)
    assert latest_due_slot(r, datetime(2026, 12, 1, 18, 0, tzinfo=TZ), CAL) is None
    # Fixed-time slot can still run hours later (default 12h)
    w = make_report(schedule={"at": "08:00", "days": ["sat"]})
    assert latest_due_slot(w, datetime(2026, 12, 5, 14, 0, tzinfo=TZ), CAL) is not None
    assert latest_due_slot(w, datetime(2026, 12, 6, 9, 0, tzinfo=TZ), CAL) is None


def test_due_jobs_one_per_view_and_inactive_skipped():
    now = datetime(2026, 12, 1, 10, 16, tzinfo=TZ)
    reports = [make_report(), make_report(id="off", enabled=False), make_report(id="mail", email_covered=True)]
    jobs = due_jobs(reports, now, CAL)
    assert {(j["report_id"], j["view"]) for j in jobs} == {("uoa_stocks", "main"), ("uoa_stocks", "technical")}
    assert jobs[0]["slot_key"] == slot_key("uoa_stocks", jobs[0]["view"], jobs[0]["slot_time"])


def test_next_slot_skips_weekend():
    r = make_report()
    n = next_slot(r, datetime(2026, 12, 4, 17, 0, tzinfo=TZ), CAL)  # Friday evening
    assert n.date() == date(2026, 12, 7) and n.strftime("%H:%M") == "09:45"


def test_plan_and_remaining_demand():
    reports = [make_report(), make_report(id="low", views=["main"], priority=3)]
    rows = plan_day(reports, date(2026, 12, 1), CAL)
    assert sum(r["downloads"] for r in rows) == 27 * 2 + 27
    now = datetime(2026, 12, 1, 15, 50, tzinfo=TZ)
    # slots after 15:50: 16:00, 16:15 -> 2 slots x 2 views for priority-1 report
    assert remaining_demand(reports, now, CAL, max_priority=1) == 4
    assert remaining_demand(reports, now, CAL, max_priority=0) == 0


def test_barchart_view_parameters():
    r = make_report(views=["main", "moving_averages", "mini_chart", "pre_post_market"])
    assert [r.view_param(v) for v in r.views] == ["main", "movingAverages", "tile", "extended"]
    assert make_report(view_params={"main": "x"}).view_param("main") == "x"
    from collector.browser.adapters.base import with_query
    assert with_query("https://www.barchart.com/a?orderBy=v", viewName="tile").endswith("orderBy=v&viewName=tile")


# ---------------------------------------------------------------- schedule types added for scope section 2
def test_overnight_window_runs_past_midnight():
    r = make_report(schedule={"every": "60m", "window": "overnight", "days": "daily"})
    slots = slots_for_day(r.schedule, date(2026, 12, 1), CAL)
    assert slots[0] == datetime(2026, 12, 1, 20, 0, tzinfo=TZ)
    assert slots[-1] == datetime(2026, 12, 2, 4, 0, tzinfo=TZ)
    assert len(slots) == 9
    # 01:00 on the next morning belongs to the previous day's window
    assert latest_due_slot(r, datetime(2026, 12, 2, 1, 5, tzinfo=TZ), CAL) == datetime(2026, 12, 2, 1, 0, tzinfo=TZ)


def test_named_session_windows_and_hourly():
    r = make_report(schedule={"every": "2h", "window": "regular"})
    slots = slots_for_day(r.schedule, date(2026, 12, 1), CAL)
    assert [s.strftime("%H:%M") for s in slots] == ["09:30", "11:30", "13:30", "15:30"]
    assert r.schedule.describe() == "every 2h, regular (trading)"


def test_manual_only_is_never_scheduled():
    r = make_report(schedule={"manual": True})
    assert slots_for_day(r.schedule, date(2026, 12, 1), CAL) == []
    assert next_slot(r, datetime(2026, 12, 1, 9, 0, tzinfo=TZ), CAL) is None
    assert r.schedule.describe() == "manual only"


def test_monthly_days_including_last_day():
    r = make_report(schedule={"at": "17:00", "days": "daily", "month_days": [1, -1]})
    assert slots_for_day(r.schedule, date(2026, 12, 1), CAL)
    assert not slots_for_day(r.schedule, date(2026, 12, 2), CAL)
    assert slots_for_day(r.schedule, date(2026, 12, 31), CAL)
    assert slots_for_day(r.schedule, date(2027, 2, 28), CAL)       # last day of February
    assert "day 1,last of month" in r.schedule.describe()


def test_earnings_runs_saturday_0530_eastern():
    r = load_register().get("earnings_weekly")
    assert len(r.views) == 6
    assert [s.strftime("%a %H:%M") for s in slots_for_day(r.schedule, date(2026, 12, 5), CAL)] == ["Sat 05:30"]
