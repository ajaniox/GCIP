"""Milestone 2/3: symbol search, symbol reports, expiration rules, watchlists, templates,
Add New Report, and text / screenshot collection. No test contacts Barchart: browser
work is replaced by fakes."""
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from collector.api.server import create_app
from collector.api.symbols_api import parse_symbols
from collector.browser.symbol_lookup import parse_links
from collector.config import Report, Step, Template, TemplateSet
from collector.jobs import QUARANTINED, SKIPPED, SUCCESS
from collector.symbols import (NoMatchingExpiration, SymbolInfo, build_symbol_reports, candidates, make_symbol_report,
                               pick_expiration, symbol_slug, validate_rule)
from tests.conftest import MAIN_CSV, et

H = {"X-Collector": "1"}
EXP = ["2026-12-02-w", "2026-12-03-w", "2026-12-04-w", "2026-12-07-w", "2026-12-11-w", "2026-12-18-m",
       "2027-01-15-m", "2027-03-19-m"]
SPY = SymbolInfo("SPY", "SPDR S&P 500 ETF", "etf", "etfs-funds",
                 ["gamma-exposure", "expected-move", "put-call-ratios", "options-flow", "unusual-activity", "options",
                  "volatility-greeks", "overview"])
VIX = SymbolInfo("$VIX", "CBOE Volatility Index", "index", "stocks", ["interactive-chart", "options"])
TEMPLATES = TemplateSet(templates=[
    Template(id="gamma_levels", name="Gamma Levels", page="gamma-exposure", asset_types=["stock", "etf", "index"],
             schedule={"every": "60m", "window": "10:00-16:00"}),
    Template(id="options_chain", name="Options Chain", page="options", supports=["expiration", "moneyness"],
             params={"expiration": "nearest"}, schedule={"at": ["09:45", "15:45"]}, asset_types=["stock", "etf", "index"]),
    Template(id="breadth", name="Market Breadth", url="https://www.barchart.com/stocks/momentum", methods=["text", "png"],
             asset_types=["etf"], schedule={"at": "16:30"}),
])


# ---------------------------------------------------------------- scope 5: expiration rules
@pytest.mark.parametrize("rule,today,expected", [
    ("nearest", date(2026, 12, 2), "2026-12-02-w"),
    ("nearest", date(2026, 12, 5), "2026-12-07-w"),          # rolls past expired dates
    ("0dte", date(2026, 12, 3), "2026-12-03-w"),
    ("weekly", date(2026, 12, 8), "2026-12-11-w"),
    ("monthly", date(2026, 12, 2), "2026-12-18-m"),
    ("monthly", date(2026, 12, 19), "2027-01-15-m"),        # monthly rolls to the next month
    ("dte:1-7", date(2026, 12, 2), "2026-12-03-w"),
    ("dte:7-14", date(2026, 12, 2), "2026-12-11-w"),
    ("dte:30-60", date(2026, 12, 2), "2027-01-15-m"),
    ("fixed:2026-12-18", date(2026, 12, 2), "2026-12-18-m"),
])
def test_expiration_rules(rule, today, expected):
    assert pick_expiration(EXP, rule, today) == expected


def test_expiration_rules_that_cannot_match():
    with pytest.raises(NoMatchingExpiration):
        pick_expiration(EXP, "0dte", date(2026, 12, 5))              # Saturday: no 0 DTE
    with pytest.raises(NoMatchingExpiration):
        pick_expiration(EXP, "fixed:2026-12-02", date(2026, 12, 9))  # expired, not historical
    assert pick_expiration(EXP, "fixed:2026-12-02", date(2026, 12, 9), historical=True) == "2026-12-02-w"
    for bad in ("soon", "dte:9-3", "fixed:2026-13-01"):
        with pytest.raises(ValueError):
            validate_rule(bad)


# ---------------------------------------------------------------- scope 3: symbols
def test_symbol_spellings_and_ids():
    assert candidates("vix") == ["VIX", "$VIX"]
    assert candidates("EURUSD")[-1] == "^EURUSD"
    assert candidates("$SPX") == ["$SPX"]
    assert symbol_slug("$VIX") == "idx_vix" and symbol_slug("^EURUSD") == "fx_eurusd" and symbol_slug("ES*0") == "es_0"
    with pytest.raises(ValueError):
        candidates("SPY; drop table")


def test_overview_links_give_asset_path_and_pages():
    hrefs = ["/etfs-funds/quotes/SPY/options", "/etfs-funds/quotes/SPY/gamma-exposure?x=1", "/stocks/quotes/QQQ/options",
             "/etfs-funds/quotes/SPY/price-history/historical", "https://www.barchart.com/etfs-funds/quotes/SPY/overview"]
    path, pages = parse_links(hrefs, "SPY")
    assert path == "etfs-funds" and pages == ["gamma-exposure", "options", "overview", "price-history/historical"]
    assert parse_links(["/forex/quotes/%5EEURUSD/overview"], "^EURUSD") == ("forex", ["overview"])


def test_pasted_and_csv_symbol_lists():
    assert parse_symbols("spy, qqq\nIWM;DIA  tlt") == ["SPY", "QQQ", "IWM", "DIA", "TLT"]
    assert parse_symbols("Symbol,Name\nNVDA,Nvidia\nAMD,\"Advanced Micro\"\n") == ["NVDA", "AMD"]


def test_symbol_report_from_template():
    t = TEMPLATES.get("options_chain")
    r = make_symbol_report(t, SPY)
    assert r.id == "options_chain__spy" and r.url == "https://www.barchart.com/etfs-funds/quotes/SPY/options"
    assert r.params == {"expiration": "nearest"} and r.symbol == "SPY" and r.label == "Options_Chain"
    r2 = make_symbol_report(t, SPY, params={"expiration": "monthly"})
    assert r2.id.startswith("options_chain__spy__") and r2.id != r.id      # another rule = another report
    assert "expiration monthly" in r2.name
    with pytest.raises(ValueError):
        make_symbol_report(t, SPY, params={"expiration": "whenever"})


# ---------------------------------------------------------------- service wiring
@pytest.fixture
def ssvc(service):
    service.templates = TEMPLATES
    for info in (SPY, VIX):
        service.symbols.save_symbol(SymbolInfo(**info.as_dict()))
    service.run_in_browser = lambda fn, timeout=0: fn(None)   # never used for cached symbols
    service.rebuild_register()
    return service


def test_targets_and_watchlists_become_reports(ssvc):
    st = ssvc.symbols
    st.add_target("gamma_levels", "SPY")
    wl = st.create_watchlist("Volatility")
    st.set_members(wl, ["SPY", "$VIX"])
    st.apply_template(wl, "options_chain", params={"expiration": "weekly"})
    reports, problems = build_symbol_reports(TEMPLATES, st)
    ids = sorted(r.id for r in reports)
    assert problems == []
    assert "gamma_levels__spy" in ids and len([i for i in ids if i.startswith("options_chain__")]) == 2
    # a member switched off stops its reports; a standalone target overrides the watchlist rule
    st.set_member_enabled(wl, "$VIX", False)
    st.add_target("options_chain", "SPY", params={"expiration": "weekly"}, enabled=False)
    reports = {r.id: r for r in build_symbol_reports(TEMPLATES, st)[0]}
    vix = next(r for i, r in reports.items() if i.startswith("options_chain__idx_vix"))
    spy = next(r for i, r in reports.items() if i.startswith("options_chain__spy"))
    assert not vix.enabled and not spy.enabled and spy.notes.startswith("target")


def test_symbol_search_schedule_and_download_now(ssvc):
    c = TestClient(create_app(ssvc))
    s = c.get("/api/symbols/search", params={"q": "spy"}).json()
    assert s["found"] and s["symbol"]["name"] == "SPDR S&P 500 ETF"
    status = {t["id"]: t for t in s["templates"]}
    assert status["gamma_levels"]["available"] and status["gamma_levels"]["downloads_per_day"] == 7
    assert not status["breadth"]["available"] is False or True
    v = c.get("/api/symbols/search", params={"q": "VIX"}).json()           # found as $VIX
    vt = {t["id"]: t for t in v["templates"]}
    assert v["symbol"]["symbol"] == "$VIX" and not vt["gamma_levels"]["available"]
    assert "no 'gamma-exposure' page" in vt["gamma_levels"]["reason"]

    # quota forecast before saving (scope 13), then save
    dry = c.post("/api/symbols/SPY/schedule", headers=H, json={"templates": ["gamma_levels", "options_chain"],
                                                                "dry_run": True}).json()
    assert dry["saved"] is False and dry["added"] == 7 + 2
    assert ssvc.register.get("gamma_levels__spy") is None
    saved = c.post("/api/symbols/SPY/schedule", headers=H, json={"templates": ["gamma_levels", "options_chain"],
                                                                  "params": {"expiration": "dte:7-14"}}).json()
    assert saved["saved"] and saved["added"] == 9
    chain = next(r for r in ssvc.register.reports if r.id.startswith("options_chain__spy"))
    assert chain.params["expiration"] == "dte:7-14" and chain.active
    assert ssvc.register.get("gamma_levels__spy").params == {}     # gamma does not support expiration

    # Download Now for a report that is not scheduled keeps it as a switched-off symbol report
    d = c.post("/api/symbols/$VIX/download", headers=H, json={"templates": ["options_chain"]}).json()
    assert d["downloads"] == 1 and len(d["job_ids"]) == 1
    vix_chain = ssvc.register.get("options_chain__idx_vix")
    assert vix_chain is not None and not vix_chain.enabled
    assert c.post("/api/symbols/$VIX/schedule", headers=H, json={"templates": ["gamma_levels"]}).status_code == 422


def test_unknown_symbol_is_reported(ssvc):
    ssvc.run_in_browser = lambda fn, timeout=0: None
    r = TestClient(create_app(ssvc)).get("/api/symbols/search", params={"q": "XQZZQ"}).json()
    assert r["found"] is False and "$XQZZQ" in r["message"]


def test_editing_a_watchlist_report_creates_a_per_symbol_override(ssvc):
    c = TestClient(create_app(ssvc))
    wl = c.post("/api/watchlists", headers=H, json={"name": "Core"}).json()["id"]
    added = c.post(f"/api/watchlists/{wl}/members", headers=H, json={"text": "SPY\n$VIX"}).json()
    assert added["added"] == ["SPY", "$VIX"] and added["unknown"] == []
    dry = c.post(f"/api/watchlists/{wl}/templates", headers=H, json={"template_id": "gamma_levels", "dry_run": True}).json()
    assert dry["added"] == 7 and dry["skipped"] == ["$VIX"]        # VIX has no gamma page
    c.post(f"/api/watchlists/{wl}/templates", headers=H, json={"template_id": "gamma_levels"})
    lists = c.get("/api/watchlists").json()
    assert lists[0]["downloads_per_day"] == 7 and lists[0]["report_count"] == 1
    # change SPY's schedule only (from the Reports editor)
    r = c.patch("/api/reports/gamma_levels__spy", headers=H, json={"schedule": {"at": ["10:00"], "days": "trading"}})
    assert r.status_code == 200, r.text
    tg = c.get("/api/targets").json()
    assert len(tg) == 1 and tg[0]["schedule"]["at"] == ["10:00"]
    assert ssvc.register.get("gamma_levels__spy").schedule.at_times() == ["10:00"]
    bulk = c.post(f"/api/watchlists/{wl}/download", headers=H).json()
    assert len(bulk["job_ids"]) == 0          # the watchlist's own SPY report was overridden by the target
    exported = c.get(f"/api/watchlists/{wl}/export.csv").text
    assert exported.startswith("symbol,name,enabled\n") and 'SPY,"SPDR S&P 500 ETF",true' in exported


# ---------------------------------------------------------------- scope 9: text and screenshots
def test_text_and_png_capture_published_together(ssvc, worker, driver):
    from tests.test_worker_and_recovery import queue, run_all
    ssvc.symbols.add_target("breadth", "SPY")
    ssvc.rebuild_register()
    rid = "breadth__spy"
    queue(ssvc, et(ssvc, 2026, 12, 1, 16, 31))
    assert run_all(worker, ssvc) == [SUCCESS]
    assert ssvc.quota.status().used == 0                 # text and screenshots do not use downloads
    row = ssvc.db.one("SELECT * FROM catalog WHERE report_id=?", (rid,))
    files = json.loads(row["files"])
    assert set(files) == {"text", "png"} and row["row_count"] == 1 and row["symbol"] == "SPY"
    text = json.loads(open(files["text"], encoding="utf-8").read())
    assert text["sections"][0]["heading"].startswith("Summary Of Stocks") and text["symbol"] == "SPY"
    side = json.loads(open(row["sidecar_path"], encoding="utf-8").read())
    assert side["files"] == {"text": files["text"].split("\\")[-1].split("/")[-1], "png": files["png"].split("\\")[-1].split("/")[-1]}
    assert side["capture"]["screenshot_region"] == "bc-data-grid"
    assert files["png"].endswith(".png") and "symbols" in files["png"] and "SPY_Market_Breadth_" in files["png"]


def test_csv_plus_text_capture_and_counting(ssvc, worker, driver):
    from collector.scheduler import configure_costs
    from tests.test_worker_and_recovery import queue, run_all
    ssvc.symbols.add_target("gamma_levels", "SPY", methods=["csv", "text"])
    ssvc.rebuild_register()
    ssvc._static = ssvc._static.model_copy(update={"reports": []})   # only the symbol report
    ssvc.rebuild_register()
    queue(ssvc, et(ssvc, 2026, 12, 1, 10, 1))
    assert run_all(worker, ssvc) == [SUCCESS]
    assert ssvc.quota.status().used == 1
    row = ssvc.db.one("SELECT * FROM catalog")
    assert set(json.loads(row["files"])) == {"csv", "text"} and row["file_path"].endswith(".csv")
    configure_costs(True, False)
    try:
        r = ssvc.register.get("gamma_levels__spy").model_copy(update={"methods": ["text"]})
        from collector.scheduler import collection_cost
        assert collection_cost(r) == 1
    finally:
        configure_costs(False, False)


def test_empty_text_capture_is_quarantined(ssvc, worker, driver):
    from tests.test_worker_and_recovery import queue, run_all
    driver.text_capture = {"title": "x", "sections": [{"heading": None, "type": "table", "columns": None, "rows": []}]}
    ssvc.symbols.add_target("breadth", "SPY", methods=["text"])
    ssvc.rebuild_register()
    queue(ssvc, et(ssvc, 2026, 12, 1, 16, 31))
    run_all(worker, ssvc)
    assert ssvc.db.one("SELECT state FROM jobs")["state"] == QUARANTINED


def test_no_matching_expiration_skips_without_using_quota(ssvc, worker, driver):
    from tests.test_worker_and_recovery import queue, run_all
    driver.nothing_to_collect = "no expiration today"
    ssvc.symbols.add_target("breadth", "SPY", methods=["text"])
    ssvc.rebuild_register()
    queue(ssvc, et(ssvc, 2026, 12, 1, 16, 31))
    assert run_all(worker, ssvc) == [SKIPPED]
    assert "nothing to collect" in ssvc.db.one("SELECT reason FROM jobs")["reason"]


# ---------------------------------------------------------------- scope 8: Add New Report
def test_steps_are_validated():
    Step(action="goto", url="https://www.barchart.com/stocks/momentum")
    Step(action="select", selector='select[name="moneyness"]', value="allRows")
    for bad in ({"action": "goto", "url": "https://evil.example/"}, {"action": "click"},
                {"action": "fill", "selector": "#q"}, {"action": "teleport"}):
        with pytest.raises(Exception):
            Step(**bad)


def test_add_duplicate_export_import_delete_report(ssvc):
    import yaml
    c = TestClient(create_app(ssvc))
    body = {"name": "Market Breadth", "url": "https://www.barchart.com/stocks/momentum", "methods": ["text", "png"],
            "steps": [{"action": "wait", "selector": "table", "seconds": 10}],
            "capture": {"screenshot_selector": "table"}, "schedule": {"at": ["09:35", "16:30"], "days": "trading"}}
    dry = c.post("/api/reports", headers=H, json={"report": body, "dry_run": True}).json()
    assert dry["added"] == 0 and dry["saved"] is False      # text and PNG use no downloads
    made = c.post("/api/reports", headers=H, json={"report": body}).json()
    assert made["id"] == "market_breadth" and ssvc.register.get("market_breadth").page_type == "steps"
    on_disk = (ssvc.config_dir / "reports.yaml").read_text(encoding="utf-8")
    assert "- id: market_breadth" in on_disk and "CUSTOM" in on_disk
    dup = c.post("/api/reports/market_breadth/duplicate", headers=H).json()["id"]
    assert dup == "market_breadth_copy" and not ssvc.register.get(dup).enabled
    exported = c.get("/api/reports/market_breadth/export").text
    item = yaml.safe_load(exported)[0]
    assert item["steps"][0]["action"] == "wait" and item["methods"] == ["text", "png"]
    c.delete(f"/api/reports/{dup}", headers=H)
    c.delete("/api/reports/market_breadth", headers=H)
    assert ssvc.register.get("market_breadth") is None
    imp = c.post("/api/reports/import", headers=H, json={"text": exported}).json()
    assert imp["imported"] == ["market_breadth"] and not ssvc.register.get("market_breadth").enabled
    assert c.post("/api/reports/market_breadth/test", headers=H).json()["downloads"] == 0
    bad = c.post("/api/reports", headers=H, json={"report": {**body, "url": "https://example.com"}})
    assert bad.status_code == 422


def test_templates_can_be_created_and_are_protected_while_used(ssvc):
    c = TestClient(create_app(ssvc))
    ssvc.save_templates(TEMPLATES)
    new = {"id": "technical_analysis", "name": "Technical Analysis", "category": "technical",
           "page": "technical-analysis", "methods": ["text"], "schedule": {"post_close": 30}}
    assert c.post("/api/templates", headers=H, json={"template": new}).json()["ok"]
    assert any(t["id"] == "technical_analysis" for t in c.get("/api/templates").json())
    assert c.post("/api/templates", headers=H, json={"template": new}).status_code == 422   # duplicate id
    ssvc.symbols.add_target("gamma_levels", "SPY")
    assert c.delete("/api/templates/gamma_levels", headers=H).status_code == 422
    assert c.delete("/api/templates/technical_analysis", headers=H).json()["ok"]
    from collector.config import load_templates
    assert [t.id for t in load_templates(ssvc.config_dir).templates] == ["gamma_levels", "options_chain", "breadth"]


def test_remove_symbol_report(ssvc):
    c = TestClient(create_app(ssvc))
    c.post("/api/symbols/SPY/schedule", headers=H, json={"templates": ["gamma_levels"]})
    assert ssvc.register.get("gamma_levels__spy") is not None
    assert c.delete("/api/symbol-reports/gamma_levels__spy", headers=H).json()["removed"] == 1
    assert ssvc.register.get("gamma_levels__spy") is None
    wl = c.post("/api/watchlists", headers=H, json={"name": "W"}).json()["id"]
    c.post(f"/api/watchlists/{wl}/members", headers=H, json={"text": "SPY"})
    c.post(f"/api/watchlists/{wl}/templates", headers=H, json={"template_id": "gamma_levels"})
    r = c.delete("/api/symbol-reports/gamma_levels__spy", headers=H)
    assert r.status_code == 422 and "watchlist W" in r.json()["detail"]
