# Acceptance status (scope sections 15 and 16)

Version 0.2.1, 2 Dec 2026. "Live" = done on barchart.com with the Premier account; "Tests" = automated
tests (104, fake browser, `.venv\Scripts\python -m pytest`).

## Acceptance demonstration (section 15)

| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Schedule an existing general report; download multiple views; verify original CSV contents | **Done** | Live: Earnings Within 7 Days, all 6 views (317 rows each, different columns per view); UOA ETFs (957 rows), Most Active Options (481 rows); Dividends Calendar dates 1 and 2 (dividend, yield, ex-div and payable dates). Scheduled Saturday 05:30 / 05:45 ET. |
| 2 | Search SPY and download selected reports; search VIX and TLT and schedule supported reports | **Done** (VIX/TLT scheduling: ready, your choice what to schedule) | Live: SPY, VIX (found as `$VIX`), TLT looked up, all 7 options templates available. SPY: 7 reports downloaded - Gamma Levels 40 rows, Expected Move 33, Put Call Ratios 33, Options Flow 200, UOA 3,059, Options Chain 362, Volatility Greeks 362. Scheduling with the downloads forecast: tests + dashboard (not left switched on, to keep your daily plan unchanged). |
| 3 | Previously unconfigured stock, collected without source-code edits | **Done** | Live: NVDA looked up and its Technical Chart collected as `NVDA_Technical_Chart_20261201_2225.png`. |
| 4 | Watchlist: create, import/paste, apply a template, schedule several symbols | **Done** | Live (dashboard, headless run): watchlist created, `SPY TLT` pasted and looked up, Expected Move applied with forecast 48 → 54 (+6). Tests: CSV import, member on/off, per-symbol override, bulk download, export. |
| 5 | Add and test an unconfigured Barchart report with supported actions; URL, method and schedule | **Done** | Live: *Market Breadth* (/stocks/momentum) added through Add New Report with a wait step, text + PNG, schedule 09:35/12:00/16:30; tested (0 downloads). Preview of the page showed its dropdowns and tables. |
| 6 | Expiration/strike filter and automatic expiry rollover | **Done** | Live: Options Chain and Volatility Greeks with rule `nearest` chose `2026-12-02-w`, strike range *Show All*, recorded in the sidecar. Tests: nearest, weekly, monthly, 0dte, dte ranges, fixed and expired dates, rolling past expired dates. |
| 7 | Capture webpage text and a targeted PNG; schedule both; verify files | **Done** | Live: breadth JSON (issues and share volume per exchange, new highs/lows 5-day to YTD per exchange, MA participation 5-200 day for today/yesterday/last week/last month) and PNG of exactly that region; NVDA chart PNG. |
| 8 | Quota forecast, multiple views, manual reserve, enforcement | **Done** | Forecast before every schedule change (Reports, Symbol search, Watchlists, Add New Report). Tests: reserve-before-click, cap never exceeded under concurrency, reserve kept for manual, priority shedding, uncertain clicks counted. |
| 9 | Saturday earnings and dividends, time zones, restart persistence, network recovery, login/CAPTCHA pause, tray, startup | **Done**, startup task to be installed on the production PC | Earnings Sat 05:30 ET (04:30 CT, 6 views), dividends Sat 05:45 ET (5 dates); ET/CT on the dashboard; restarted many times today with recovery of in-flight jobs; retries/circuit breaker and login/CAPTCHA pause covered by tests; tray icon running; `Install.cmd` registers the logon task (tested installer, without registering it here). |
| 10 | At least 24 hours of continuous operation; CPU, RAM, job results, remaining defects | **To run** | Tool ready: `scripts\soak_test.py --hours 24` writes `docs\test_evidence\soak_report_*.md`. Needs collection resumed for 24 h (a trading day). Measured so far: collector + browser ≈ 1.07 GB while the browser is open, CPU ≈ 2 %; the browser now closes after 10 idle minutes. |

## Milestones (section 16)

| Milestone | Status |
|---|---|
| **M1** Existing CSV collection, scheduling, quota verification | Complete. 5 reports on, all verified live; all schedule types (5/15/30 min, hourly, two-hourly, fixed times, daily/weekly/monthly, weekends, sessions incl. overnight, manual only); holidays and early closes; stale slots skipped. |
| **M2** Custom reports, universal symbol search, watchlists, templates, scheduling | Complete. Symbol search (any asset type, availability per symbol), 8 templates (7 options + chart), watchlists, Add New Report with steps, preview, duplicate, import/export, per-symbol overrides. |
| **M3** Webpage text, targeted screenshots, scheduled capture, agreed initial coverage | Complete for the mechanisms (CSV/text/PNG in any combination, scheduled). *Initial report coverage* still to be agreed (scope 11): 81 general reports registered, 8 templates. |
| **M4** Recovery, packaging, continuous testing, fixes, source, documentation | Complete except the 24-hour run (item 10). Installer/upgrader/uninstaller, release zip, docs: INSTALL, USER_GUIDE, RECOVERY, KNOWN_LIMITATIONS, DEPENDENCIES, this file. |

## Open decisions for you

1. Which VIX/TLT/other symbol reports to switch on (each shows its daily downloads first).
2. The agreed initial report inventory (scope 11).
3. Barchart's allowance reset time, and whether text/screenshots count (Settings).
4. Run the 24-hour test on a trading day with collection resumed.
