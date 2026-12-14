from datetime import datetime

from collector.browser.adapters import AdapterError
from collector.browser.guard import GuardResult, GuardState, classify
from collector.jobs import FAILED, PENDING, QUARANTINED, RUNNING, SKIPPED, SUCCESS
from tests.conftest import MAIN_CSV, et


def queue(svc, when):
    svc.now = lambda: when            # the worker sees the same clock as the scheduler
    return svc.schedule_tick(when)


def run_all(worker, svc, limit=20):
    states = []
    for _ in range(limit):
        job = svc.jobs.next_pending()
        if job is None:
            break
        states.append(worker.run_job(job))
    return states


def test_scheduled_slot_is_collected_validated_and_catalogued(service, worker):
    assert queue(service, et(service, 2026, 12, 1, 10, 16)) == 3   # 2 views + 1 etf view
    assert queue(service, et(service, 2026, 12, 1, 10, 17)) == 0   # duplicate guard
    assert run_all(worker, service) == [SUCCESS, SUCCESS, SUCCESS]
    files = service.db.query("SELECT * FROM catalog ORDER BY id")
    assert len(files) == 3
    assert service.quota.status().confirmed == 3
    first = service.db.one("SELECT * FROM jobs WHERE report_id='uoa_stocks' AND view='main'")
    assert first["state"] == SUCCESS and "UOA_Stocks_" in first["file_path"]


def test_same_slot_never_runs_twice_after_restart(service, worker):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    run_all(worker, service)
    service.recover()
    assert queue(service, et(service, 2026, 12, 1, 10, 20)) == 0


def test_older_pending_slot_is_superseded(service, worker):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    queue(service, et(service, 2026, 12, 1, 10, 31))
    skipped = service.db.query("SELECT * FROM jobs WHERE state='SKIPPED'")
    assert {r["reason"] for r in skipped} == {"superseded by a newer slot"}
    assert len(service.db.query("SELECT * FROM jobs WHERE state='PENDING'")) == 3


def test_wrong_view_detected_by_identical_columns(service, worker, driver):
    driver.files["technical"] = MAIN_CSV          # page ignored the view switch
    queue(service, et(service, 2026, 12, 1, 10, 16))
    states = run_all(worker, service)
    tech = service.db.one("SELECT * FROM jobs WHERE view='technical'")
    assert tech["state"] == QUARANTINED
    assert "identical to the 'main' view" in tech["last_error"]


def test_login_required_pauses_then_resumes_without_using_quota(service, worker, driver):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    driver.open_guard = GuardResult(GuardState.LOGIN_REQUIRED, "redirected to /login")
    driver.guard_sequence = [GuardResult(GuardState.LOGIN_REQUIRED), GuardResult(GuardState.OK)]
    job = service.jobs.next_pending()
    assert worker.run_job(job) == PENDING
    row = service.jobs.get(job["id"])
    assert row["state"] == PENDING and row["attempts"] == 0
    assert service.quota.status().used == 0
    assert service.status() == "running"                  # attention cleared after resume
    events = [e["message"] for e in service.db.query("SELECT message FROM events")]
    assert any("log in" in m for m in events)
    driver.open_guard = GuardResult(GuardState.OK)
    assert worker.run_job(service.jobs.next_pending()) == SUCCESS


def test_failures_retry_then_fail_and_trip_breaker(service, worker, driver):
    driver.fail_download = AdapterError("download button not found")
    queue(service, et(service, 2026, 12, 1, 10, 16))
    states = run_all(worker, service)
    assert service.quota.status().used == 0                # never clicked -> released
    rows = service.db.query("SELECT * FROM jobs WHERE report_id='uoa_stocks'")
    assert all(r["state"] in (FAILED, PENDING) for r in rows)
    assert "uoa_stocks" in service.broken_reports()


def test_click_without_file_counts_as_uncertain(service, worker, driver):
    driver.fail_download = TimeoutError("no download event")
    driver.fail_after_click = True
    service.enqueue_manual("etf", "main")
    worker.run_job(service.jobs.next_pending())
    st = service.quota.status()
    assert st.uncertain == 1 and st.used == 1


def test_quota_exhaustion_skips_low_priority_first(service, worker):
    service.settings.quota.daily_cap = 12
    service.settings.quota.safety_reserve = 0
    # 15:50: uoa_stocks (p1) still needs 2 slots x 2 views = 4 after this one
    for i in range(8):
        service.quota.reserve(None)
    service.now = lambda: et(service, 2026, 12, 1, 15, 50)
    queue(service, et(service, 2026, 12, 1, 15, 46))
    etf = service.db.one("SELECT * FROM jobs WHERE report_id='etf'")
    worker.run_job(etf)
    assert service.jobs.get(etf["id"])["state"] == SKIPPED


def test_disabled_report_job_is_skipped(service, worker):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    reg = service.register
    reg.reports[0].enabled = False
    assert run_all(worker, service)[:2] == [SKIPPED, SKIPPED]


def test_recovery_publishes_clicked_download_and_requeues_unclicked(service, worker):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    a, b = service.db.query("SELECT * FROM jobs WHERE report_id='uoa_stocks' ORDER BY id")
    # job a: crashed after the click, file already in staging
    ra = service.quota.reserve(a["id"])
    service.jobs.set_state(a["id"], RUNNING, reservation_id=ra, attempts=1)
    service.jobs.mark_clicked(a["id"])
    service.files.staging_path(a["id"], "x.csv").write_text(MAIN_CSV)
    # job b: crashed before the click
    rb = service.quota.reserve(b["id"])
    service.jobs.set_state(b["id"], RUNNING, reservation_id=rb, attempts=1)
    summary = service.recover()
    assert summary["published"] == 1 and summary["requeued"] == 1 and summary["released"] == 1
    assert service.jobs.get(a["id"])["state"] == SUCCESS
    assert service.jobs.get(b["id"])["state"] == PENDING
    assert service.quota.status().used == 1
    assert not list(service.files.staging.iterdir())


def test_pause_persists_in_database(service):
    service.pause("test")
    assert service.status() == "paused"
    from collector.service import Service
    again = Service(service.config_dir, settings=service.settings, register=service.register)
    assert again.status() == "paused"
    again.resume()
    assert service.status() == "running"


def test_guard_classification():
    assert classify("https://www.barchart.com/login", "", []).state == GuardState.LOGIN_REQUIRED
    assert classify("https://www.barchart.com/x", "Please verify you are human", []).state == GuardState.VERIFICATION
    assert classify("https://www.barchart.com/x", "", ["https://www.google.com/recaptcha/api2"]).state == GuardState.VERIFICATION
    assert classify("https://www.barchart.com/x", "Unusual Options Activity ... Log In", []).ok
    assert classify("https://www.barchart.com/x", "You have reached your download limit", []).state == GuardState.SITE_LIMIT


def test_stale_slot_is_skipped_without_using_quota(service, worker, driver):
    # Queued at 16:15, but the collector was paused until the next morning.
    queue(service, et(service, 2026, 12, 1, 16, 15))
    service.now = lambda: et(service, 2026, 12, 2, 8, 0)
    assert set(run_all(worker, service)) == {SKIPPED}
    assert service.quota.status().used == 0
    reasons = {r["reason"] for r in service.db.query("SELECT reason FROM jobs")}
    assert all(r.startswith("too late") for r in reasons)


def test_slightly_late_slot_still_runs(service, worker):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    service.now = lambda: et(service, 2026, 12, 1, 10, 25)     # 10 min late, interval is 15 min
    assert run_all(worker, service) == [SUCCESS, SUCCESS, SUCCESS]


# ---------------------------------------------------------------- dividends calendar (scope section 12)
def test_calendar_view_params():
    import pytest
    from collector.browser.adapters import adapter_for
    from collector.browser.adapters.calendar_tabs import CalendarTabsAdapter, parse_param
    assert adapter_for("calendar_tabs") is CalendarTabsAdapter
    assert parse_param("dividends:3") == ("dividends", 3)
    for bad in ("dividends", "splits:1", "dividends:0"):
        with pytest.raises(AdapterError):
            parse_param(bad)


import pytest as _pytest


@_pytest.mark.parametrize("share,expected", [(True, [SUCCESS, SUCCESS]), (False, [SUCCESS, QUARANTINED])])
def test_dates_with_identical_columns(service, worker, driver, share, expected):
    from collector.config import Register
    from tests.conftest import make_report
    rep = make_report(id="divs", name="Dividends Calendar", page_type="calendar_tabs", views=["day1", "day2"],
                      view_params={"day1": "dividends:1", "day2": "dividends:2"}, views_share_columns=share,
                      schedule={"at": "05:45", "days": ["sat"]})
    service._register = Register(reports=[rep])
    driver.files["day1"] = MAIN_CSV
    driver.files["day2"] = MAIN_CSV.replace("AAPL", "MSFT")   # another date: same columns, different rows
    queue(service, et(service, 2026, 12, 5, 5, 46))
    # Without views_share_columns the wrong-view check would quarantine the second date.
    run_all(worker, service)
    assert [r["state"] for r in service.db.query("SELECT state FROM jobs ORDER BY view")] == expected


def test_dividends_report_is_configured_for_saturday():
    from collector.config import load_register
    r = load_register().get("dividends_calendar")
    assert r.page_type == "calendar_tabs" and r.views_share_columns and len(r.views) == 5
    assert all(r.view_param(v).startswith("dividends:") for v in r.views)
    assert r.schedule.at_times() == ["05:45"] and r.schedule.days == ["sat"]


def test_pause_stops_scheduled_jobs_but_not_download_now(service):
    queue(service, et(service, 2026, 12, 1, 10, 16))
    manual = service.enqueue_manual("etf", "main")
    service.pause("test")
    job = service.jobs.next_pending(manual_only=service.is_paused())
    assert job["id"] == manual
    service.jobs.set_state(manual, SUCCESS)
    assert service.jobs.next_pending(manual_only=True) is None
    assert service.jobs.next_pending(manual_only=False) is not None


def test_browser_closed_when_idle_and_reopened_for_the_next_job(service, worker, driver):
    import time as _t
    assert worker.browser_started
    worker.last_activity = _t.monotonic() - 11 * 60
    assert worker.close_if_idle() and not worker.browser_started
    queue(service, et(service, 2026, 12, 1, 10, 16))
    worker.ensure_browser()
    assert worker.browser_started and driver.started == 2
    service.settings.browser.idle_close_minutes = 0
    worker.last_activity = _t.monotonic() - 99 * 60
    assert not worker.close_if_idle()
