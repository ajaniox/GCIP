# GCIP Barchart Collector

Collects Barchart Premier reports on a schedule, keeps within the daily download
allowance, verifies every file and saves it where the GCIP platform can ingest it.
The design is described in [docs/GCIP_Barchart_Collector_Architecture.docx](docs/GCIP_Barchart_Collector_Architecture.docx).

## Quick start

Double-click **Start Collector.cmd**. The first time on a PC it installs everything (packages, Chromium,
Start-menu shortcuts, the background task that starts the collector at Windows logon), then starts the collector
and opens the dashboard at http://127.0.0.1:8765/. Every later double-click just starts the collector if needed
and opens the dashboard. Details: [docs/INSTALL.md](docs/INSTALL.md).

From a source checkout:

```bat
scripts\setup.cmd            :: once: virtual environment, packages, Chromium
scripts\login.cmd            :: once: log in to Barchart in the collector's browser
scripts\start_collector.cmd  :: run it, dashboard at http://127.0.0.1:8765/
```

Documentation: [user guide](docs/USER_GUIDE.md) · [install](docs/INSTALL.md) · [recovery](docs/RECOVERY.md) ·
[known limitations](docs/KNOWN_LIMITATIONS.md) · [dependencies](docs/DEPENDENCIES.md) · [acceptance status](docs/ACCEPTANCE.md)

What it does: scheduled and immediate collection of every registered report and of any symbol's reports
(symbol search, templates, watchlists), as Barchart's original CSV, as text/tables (JSON) and as targeted
screenshots (PNG); rolling expiration rules; quota forecast and enforcement; OneDrive/external copies;
recovery, tray icon and start with Windows.

## Commands

| Command | Purpose |
|---|---|
| `python -m collector run` | Scheduler, worker and dashboard (`--open-dashboard`, `--no-tray`) |
| `python -m collector login` | Log in to Barchart in the collector's browser profile |
| `python -m collector once REPORT [--view VIEW]` | Download one report now (counts against the allowance) |
| `python -m collector plan [--date YYYY-MM-DD]` | Projected downloads per report for a day |
| `python -m collector check` | Validate `config/settings.yaml` and `config/reports.yaml` |
| `python -m collector status` | Allowance used today and recent jobs |
| `python scripts\soak_test.py --hours 24` | Continuous-operation test report |

## Configuration

* `config/settings.yaml`: daily cap (250), safety reserve, allowance reset time, data folder,
  browser pacing, retries, notifications, dashboard port.
* `config/reports.yaml`: the report register. Reports, URLs, views, schedule, priority,
  `enabled`, `email_covered`, `verified`. Edited by hand or from the dashboard; the collector
  reloads it automatically.

* `config/templates.yaml`: report templates for any symbol (Symbol search, Watchlists).

Switched on and verified live: UOA stocks and ETFs, Most Active Options (48 downloads on a trading day),
Earnings Within 7 Days (6 views) and the Dividends Calendar (5 dates) on Saturdays. Other reports are marked
`verified: false` until a first download has been checked.

## Where files go

```
<project folder>\Downloads\        (default; change the data folder or add OneDrive on the Settings page)
  final\{asset_class}\{report_id}\{view}\{YYYY-MM-DD}\{Symbol}_{Report_Name}_{View}_{YYYYMMDD}_{HHMM}.csv  (+ .meta.json sidecar)
  final\symbols\{SYMBOL}\{report_id}\...        symbol reports (.csv / .json text / .png screenshot)
      e.g. Unusual_Options_Activity_Stocks_20261201_1400.csv, Earnings_Within_7_Days_Technical_20261205_0530.csv
      (pattern: storage.filename_pattern; no symbol and the Main view are left out of the name)
  quarantine\{YYYY-MM-DD}\    files that failed validation, with the reason and a screenshot
  staging\                    temporary; never read by GCIP
```

A file appears in `final\` only after it has passed validation. If `storage.onedrive_dir` or
`storage.external_dir` is set (Settings page), every published file and sidecar is also copied
there under the same folder structure. A failed copy (OneDrive not running, drive unplugged)
never stops collection; it is retried every 5 minutes and shown on the Overview page. GCIP can also read the
`catalog` table in `data/collector.db`.

## How it protects the allowance

* A download is reserved in the database before the browser clicks; check-and-reserve is one
  transaction, so the cap can never be exceeded.
* A click whose outcome is unknown (crash, timeout) is counted as used.
* Scheduled work stops at `daily_cap - safety_reserve`; the reserve is for manual downloads.
* When the budget gets short, lower-priority reports are skipped first.
* Each report, view and time slot has a unique key, so a slot is never downloaded twice.

## When Barchart needs you

If a page shows a login, a security check or an access message, the collector pauses
(no downloads are used), notifies you, and brings its browser window to the front. Complete
the step in that window; collection resumes automatically within 30 seconds, or press
Resume on the dashboard.

## Tests

```bat
.venv\Scripts\python -m pytest
```

The tests use a fake browser, so they never contact Barchart.

## Status of live-site work

The scheduling, quota, validation, recovery, dashboard and notification logic is complete and
tested. The parts that depend on Barchart's page layout (download button, view dropdown,
login/verification detection) reuse the selectors that worked in the previous scripts, but each
report still needs to be checked on the live site; see the `verified` flag in `reports.yaml`.
