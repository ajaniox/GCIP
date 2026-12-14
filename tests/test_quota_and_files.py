import json
import threading
from datetime import datetime

import pytest

from collector.config import QuotaSettings
from collector.quota import QuotaExhausted, QuotaGuard
from collector.storage.db import Database
from collector.storage.files import FileStore
from collector.storage.validate import validate_csv
from tests.conftest import MAIN_CSV


@pytest.fixture
def quota(tmp_path):
    db = Database(tmp_path / "q.db")
    return QuotaGuard(db, QuotaSettings(daily_cap=5, safety_reserve=2, reset_time="00:00"))


def test_scheduled_work_stops_at_cap_minus_reserve(quota):
    for _ in range(3):
        quota.reserve(None)
    with pytest.raises(QuotaExhausted):
        quota.reserve(None)
    # manual downloads may use the reserve
    quota.reserve(None, manual=True)
    quota.reserve(None, manual=True)
    with pytest.raises(QuotaExhausted):
        quota.reserve(None, manual=True)
    assert quota.status().used == 5 and quota.status().remaining == 0


def test_release_frees_and_uncertain_counts(quota):
    a = quota.reserve(None)
    b = quota.reserve(None)
    quota.release(a)
    quota.mark_uncertain(b)
    st = quota.status()
    assert st.used == 1 and st.uncertain == 1
    quota.confirm(b)  # an uncertain reservation can still be confirmed
    assert quota.status().confirmed == 1
    quota.release(b)  # a confirmed download can never be released
    assert quota.status().used == 1


def test_keep_free_protects_higher_priority(quota):
    quota.reserve(None)
    with pytest.raises(QuotaExhausted):
        quota.reserve(None, keep_free=2)   # 1 used + 1 + 2 kept > 3
    quota.reserve(None, keep_free=1)


def test_reset_time_defines_the_day(tmp_path):
    q = QuotaGuard(Database(tmp_path / "r.db"), QuotaSettings(reset_time="02:00"))
    tz = q.tz
    assert q.quota_day(datetime(2026, 12, 2, 1, 30, tzinfo=tz)) == "2026-12-01"
    assert q.quota_day(datetime(2026, 12, 2, 2, 30, tzinfo=tz)) == "2026-12-02"


def test_concurrent_reservations_never_exceed_cap(tmp_path):
    db = Database(tmp_path / "c.db")
    q = QuotaGuard(db, QuotaSettings(daily_cap=20, safety_reserve=0))
    ok = []
    def grab():
        for _ in range(10):
            try:
                q.reserve(None); ok.append(1)
            except QuotaExhausted:
                pass
    ts = [threading.Thread(target=grab) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ok) == 20 and q.status().used == 20


# ---------------------------------------------------------------- validation
def test_valid_csv_with_barchart_footer(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text(MAIN_CSV, encoding="utf-8")
    v = validate_csv(p, min_bytes=10)
    assert v.ok and v.row_count == 2 and v.footer.startswith("Downloaded from Barchart")
    assert v.columns[0] == "Symbol" and len(v.schema_signature) == 16


@pytest.mark.parametrize("content,reason", [
    ("<!DOCTYPE html><html><body>Please log in</body></html>" + " " * 200, "HTML"),
    ("Symbol,Price\n", "too small"),
    ("Symbol,Price,Volume\n" + "\n" * 120, "only 0 data rows"),
    ("Symbol,Price,Volume\n" + "\n".join("A,1" for _ in range(60)), "do not match"),
])
def test_invalid_files_rejected(tmp_path, content, reason):
    p = tmp_path / "b.csv"
    p.write_text(content, encoding="utf-8")
    v = validate_csv(p, min_bytes=20, min_rows=1)
    assert not v.ok and reason in v.reason


# ---------------------------------------------------------------- files
def test_publish_never_overwrites(tmp_path):
    fs = FileStore(tmp_path / "root")
    when = datetime(2026, 12, 1, 10, 15, 3)
    paths = []
    for i in range(2):
        staged = fs.staging_path(i, "x.csv")
        staged.write_text(MAIN_CSV)
        target, side = fs.publish(staged, "options", "uoa", "main", when, {"n": i})
        paths.append(target)
        assert json.loads(side.read_text())["file_name"] == target.name
    assert paths[0] != paths[1] and all(p.exists() for p in paths)
    assert paths[0].name == "Uoa_20261201_1015.csv"   # default pattern, 'main' view dropped
    assert paths[1].name == "Uoa_20261201_1015_1.csv"  # same minute: numbered, never overwritten
    assert paths[0].parent == tmp_path / "root" / "final" / "options" / "uoa" / "main" / "2026-12-01"
    assert not list(fs.staging.iterdir())


def test_quarantine_keeps_file_reason_and_screenshot(tmp_path):
    fs = FileStore(tmp_path / "root")
    staged = fs.staging_path(7, "x.csv")
    staged.write_text("<html>")
    stem = fs.quarantine_file(staged, 7, "bad", {"k": 1}, b"PNG")
    files = {p.suffix for p in stem.parent.iterdir()}
    assert files == {".csv", ".png", ".json"}


# ---------------------------------------------------------------- scope-style names and extra destinations
from collector.storage.files import render_name


@pytest.mark.parametrize("kw,expected", [
    (dict(name="Gamma_Levels", report_id="gamma", view="main", symbol="SPY"), "SPY_Gamma_Levels_20261201_1400"),
    (dict(name="Expected_Move", report_id="em", view="main", symbol="$VIX"), "VIX_Expected_Move_20261201_1400"),
    (dict(name="Earnings_Within_7_Days", report_id="e", view="moving_averages"), "Earnings_Within_7_Days_Moving_Averages_20261201_1400"),
    (dict(name="Market_Breadth", report_id="b", view="main"), "Market_Breadth_20261201_1400"),
])
def test_scope_style_file_names(kw, expected):
    assert render_name("{symbol}_{name}_{view}_{date}_{time}", when=datetime(2026, 12, 1, 14, 0, 7), **kw) == expected


def test_report_label_from_name():
    from tests.conftest import make_report
    assert make_report(name="Unusual Options Activity - Stocks").label == "Unusual_Options_Activity_Stocks"
    assert make_report(name="x", file_label="Gamma Levels").label == "Gamma_Levels"


def test_bad_filename_pattern_rejected():
    from collector.config import StorageSettings
    for bad in ("{date}_{time}", "{name}_{when}", "{name}:{date}"):
        with pytest.raises(Exception):
            StorageSettings(filename_pattern=bad)


def test_copy_to_extra_destinations_and_retry(tmp_path, service):
    from collector.storage.files import FileStore
    onedrive = tmp_path / "OneDrive" / "GCIP"
    blocker = tmp_path / "ext"
    blocker.write_text("not a folder")          # the external 'folder' is a file: copies there fail
    fs = FileStore(tmp_path / "root", copy_dirs=[onedrive, blocker])
    staged = fs.staging_path(1, "x.csv")
    staged.write_text(MAIN_CSV)
    target, side = fs.publish(staged, "options", "uoa", "main", datetime(2026, 12, 1, 10, 15), {}, name="UOA")
    failed = fs.copy_out(side, target)
    rel = target.relative_to(fs.final)
    assert (onedrive / rel).read_text() == MAIN_CSV and (onedrive / rel.with_name(rel.stem + ".meta.json")).exists()
    assert len(failed) == 2 and target.exists()          # failures never touch the published file

    service.files = fs
    service.pipeline.files = fs
    for src, dest, err in failed:
        service.pipeline.queue_copy(src, dest, err)
    assert service.pipeline.retry_copies() == (0, 2)
    blocker.unlink()                                     # destination becomes available again
    assert service.pipeline.retry_copies() == (2, 0)
    assert (blocker / rel).exists()
    assert service.db.one("SELECT COUNT(*) n FROM copy_pending")["n"] == 0
