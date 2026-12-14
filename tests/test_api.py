from fastapi.testclient import TestClient

from collector.api.server import create_app
from collector.config import load_register

H = {"X-Collector": "1"}


def test_status_and_lists(service):
    c = TestClient(create_app(service))
    s = c.get("/api/status").json()
    assert s["status"] == "running" and s["quota"]["cap"] == 250
    assert c.get("/").status_code == 200
    assert len(c.get("/api/reports").json()) == 2
    assert c.get("/api/jobs").json() == []


def test_writes_require_header(service):
    c = TestClient(create_app(service))
    assert c.post("/api/control/pause").status_code == 403
    assert c.post("/api/control/pause", headers=H).json()["status"] == "paused"
    assert c.post("/api/control/resume", headers=H).json()["status"] == "running"


def test_patch_preview_and_save(service):
    c = TestClient(create_app(service))
    r = c.patch("/api/reports/uoa_stocks", headers=H,
                json={"schedule": {"every": 30, "window": "09:45-16:15", "days": "trading"}, "dry_run": True}).json()
    assert r["saved"] is False and r["planned_after"] < r["planned_before"]
    r = c.patch("/api/reports/etf", headers=H, json={"enabled": False}).json()
    assert r["saved"] is True
    assert load_register(service.config_dir).get("etf").enabled is False
    bad = c.patch("/api/reports/etf", headers=H, json={"schedule": {"every": "15m"}})
    assert bad.status_code == 422


def test_today_timeline(service):
    c = TestClient(create_app(service))
    t = c.get("/api/today").json()
    assert set(t) >= {"date", "now", "trading_day", "slots"}
    assert all(s["status"] in ("upcoming", "missed", "done", "failed", "skipped", "running") for s in t["slots"])


def test_manual_download_queues_job(service):
    c = TestClient(create_app(service))
    j = c.post("/api/download", headers=H, json={"report_id": "etf", "view": "main"}).json()
    assert service.jobs.get(j["job_id"])["manual"] == 1
    assert c.post("/api/download", headers=H, json={"report_id": "etf", "view": "nope"}).status_code == 422


def test_bulk_enable_preview_and_save_keeps_comments(service):
    p = service.config_dir / "reports.yaml"
    p.write_text("# my comment\n" + p.read_text(encoding="utf-8"), encoding="utf-8")
    c = TestClient(create_app(service))
    r = c.post("/api/reports/bulk", headers=H, json={"ids": ["etf"], "enabled": False, "dry_run": True}).json()
    assert r["saved"] is False and r["planned_after"] < r["planned_before"]
    r = c.post("/api/reports/bulk", headers=H, json={"ids": ["etf", "uoa_stocks"], "enabled": False}).json()
    assert r["saved"] is True
    text = p.read_text(encoding="utf-8")
    assert "# my comment" in text
    reg = load_register(service.config_dir)
    assert not reg.get("etf").enabled and not reg.get("uoa_stocks").enabled
    assert c.post("/api/reports/bulk", headers=H, json={"ids": ["nope"], "enabled": True}).status_code == 404


def test_settings_read_edit_and_validation(service, tmp_path):
    import shutil
    from collector.config import DEFAULT_CONFIG_DIR
    shutil.copy(DEFAULT_CONFIG_DIR / "settings.yaml", service.config_dir / "settings.yaml")
    c = TestClient(create_app(service))
    s = c.get("/api/settings").json()
    keys = {f["key"] for f in s["fields"]}
    assert "quota.daily_cap" in keys and "notifications.webhook_url" in keys
    r = c.put("/api/settings", headers=H, json={"changes": {"quota.safety_reserve": 20, "quota.reset_time": "01:00",
                                                            "notifications.windows_toast": False}})
    assert r.status_code == 200
    text = (service.config_dir / "settings.yaml").read_text(encoding="utf-8")
    assert "safety_reserve: 20" in text and "# kept free for manual downloads" in text
    assert 'reset_time: "01:00"' in text and "windows_toast: false" in text
    vals = {f["key"]: f["value"] for f in r.json()["fields"]}
    assert vals["quota.safety_reserve"] == 20
    bad = c.put("/api/settings", headers=H, json={"changes": {"quota.safety_reserve": 900}})
    assert bad.status_code == 422
    assert c.put("/api/settings", headers=H, json={"changes": {"api.port": 1}}).status_code == 422


def test_full_report_edit_keeps_rest_of_file(service):
    p = service.config_dir / "reports.yaml"
    p.write_text("# header comment\n" + p.read_text(encoding="utf-8") + "\n# trailing comment\n", encoding="utf-8")
    c = TestClient(create_app(service))
    r = c.patch("/api/reports/etf", headers=H, json={"description": "ETF things: 'quoted' and \"double\"",
                                                     "schedule": {"at": ["08:00", "12:30"], "days": ["sat"]},
                                                     "priority": 5, "notes": "n1"}).json()
    assert r["saved"] is True
    text = p.read_text(encoding="utf-8")
    assert "# header comment" in text and "# trailing comment" in text
    reg = load_register(service.config_dir)
    etf = reg.get("etf")
    assert etf.description.startswith("ETF things") and etf.priority == 5 and etf.schedule.at == ["08:00", "12:30"]
    assert reg.get("uoa_stocks").views == ["main", "technical"]   # untouched neighbour
    info = {x["id"]: x for x in c.get("/api/reports").json()}
    assert info["etf"]["single_view"] is False


def test_status_reports_resources_and_copies(service):
    s = TestClient(create_app(service)).get("/api/status").json()
    assert s["resources"]["collector_memory_mb"] > 0
    assert s["copy_pending"] == 0 and s["copy_dirs"] == []


def test_today_only_lists_todays_overnight_slots(service):
    from datetime import date
    from collector.config import Register
    from tests.conftest import make_report
    service._register = Register(reports=[make_report(schedule={"every": "60m", "window": "overnight", "days": "daily"})])
    today = TestClient(create_app(service)).get("/api/today").json()
    times = [s["time"][11:16] for s in today["slots"]]
    assert all(s["time"][:10] == today["date"] for s in today["slots"])
    assert times == ["00:00", "01:00", "02:00", "03:00", "04:00", "20:00", "21:00", "22:00", "23:00"]


def test_manual_and_monthly_schedules_saved_from_dashboard(service):
    c = TestClient(create_app(service))
    r = c.patch("/api/reports/uoa_stocks", headers=H, json={"schedule": {"manual": True}}).json()
    assert r["saved"] and r["planned_after"] < r["planned_before"]
    assert service.register.get("uoa_stocks").schedule.manual
    r = c.patch("/api/reports/uoa_stocks", headers=H,
                json={"schedule": {"at": ["17:00"], "days": "daily", "month_days": [1, -1]}})
    assert r.status_code == 200 and service.register.get("uoa_stocks").schedule.month_days == [1, -1]
    assert c.patch("/api/reports/uoa_stocks", headers=H,
                   json={"schedule": {"at": ["17:00"], "month_days": [40]}}).status_code == 422
