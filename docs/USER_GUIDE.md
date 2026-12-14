# GCIP Barchart Collector - user guide

The collector downloads and captures Barchart Premier data on a schedule, keeps within the
daily download allowance, checks every file, and saves it where GCIP can read it. It does no
analysis and no trading. Everything is done from the dashboard at **http://127.0.0.1:8765/**.

## The dashboard

| Page | What it is for |
|---|---|
| **Overview** | Status, downloads left today, files collected, what is planned, problems to look at |
| **Today's schedule** | Every planned collection today and its outcome |
| **Activity** | Every job, with the reason for failures, skips and retries |
| **Files** | Every file collected, newest first |
| **Reports** | All reports (the general list and every symbol report): switch on/off, schedule, views, Download now |
| **Symbol search** | Find a symbol, choose its reports, download now or schedule |
| **Watchlists** | Groups of symbols with templates applied to all of them |
| **Templates** | The reusable per-symbol reports |
| **Add new report** | Set up any other Barchart page without code changes |
| **Settings** | Allowance, reserve, reset time, data folder, OneDrive, file names, browser, notifications |

The top bar shows the time in Eastern and Central time, what the collector is doing, and
**Pause / Resume / Restart / Stop**. *Pause* stops scheduled collection; **Download now** still works
while paused. The sidebar shows downloads left today and the collector's CPU and memory.

## Scheduling (any report)

Open a report on **Reports** and choose:

* **At fixed times** - e.g. `09:35, 12:00, 15:45`
* **Every N minutes in a window** - 5, 15, 30, 60 (hourly), 120 (two-hourly)...; the window is
  `09:45-16:15`, or a session: `premarket` 04:00-09:30, `regular` 09:30-16:00, `after_hours` 16:00-20:00,
  `overnight` 20:00-04:00 (runs past midnight), `extended` 04:00-20:00
* **Minutes after the close** - uses the real close, including early-close days
* **Manual only** - never scheduled; Download now only
* **Days** - trading days (market holidays skipped), weekdays, every day, or one weekday (weekly)
* **Days of the month** - e.g. `1, 15, last` for monthly collection

All times are Eastern; the dashboard also shows Central (Eastern - 1 hour, all year).
Before saving, the editor shows the effect on the daily downloads. A collection that was
missed (collector paused, stopped or the PC asleep) is skipped once it is too late, instead of
spending downloads on stale data; only the most recent missed slot is ever caught up.

## Symbol search (scope 3, 6, 10)

1. **Symbol search** > type a symbol (`SPY`, `VIX`, `TLT`, `NVDA`, `ESZ26`, `^EURUSD`...) > **Search**.
   The collector looks it up on Barchart (no download used): `VIX` is found as `$VIX`, `EURUSD` as `^EURUSD`.
2. The page lists every template, marked available or **not available** with the reason (Barchart has no such
   page for this symbol or subscription). Pages Barchart has for the symbol without a template are listed
   too; click one to make a template for it.
3. Tick the reports you want. For options chains and Greeks choose the **expiration rule** and **strike range**.
4. **Download selected now** (one download per CSV report), or **Schedule selected**: you see the daily
   downloads before/after and confirm. Leave *When* on "Template default" to use each template's schedule
   (e.g. gamma and ratios hourly, expected move three times a day, flow and UOA every 30 minutes,
   charts at the open and close) or set one schedule for all.
5. **Save to a watchlist** adds the symbol to a watchlist.

Each symbol report then appears on **Reports** under *Symbol reports*, where its schedule,
priority and on/off can be changed, or it can be removed.

### Expiration rules (scope 5)

| Rule | Picks |
|---|---|
| `nearest` | the first expiration that has not expired |
| `weekly` / `monthly` | the next weekly / monthly expiration |
| `0dte` | today's expiration only (skipped, without using a download, on days without one) |
| `dte:1-7`, `dte:7-14`, `dte:<a>-<b>` | the first expiration between a and b days out |
| `fixed:2026-12-18` | that date; once expired it is skipped (add `historical: true` to keep collecting it) |

The rule is applied to the page's own list of expirations at every collection, so it rolls over
automatically. The expiration and strike range actually used are written to each file's `.meta.json`.

## Watchlists (scope 7)

**Watchlists** > type a name > **Create**. Then:

* **Add symbols**: paste (`SPY, QQQ IWM` - commas, spaces or lines) or **Import CSV** (a file with a
  `Symbol` or `Ticker` column, e.g. a GCIP scanner list). Each symbol is looked up; unknown ones are listed.
  *Replace the current list* swaps the whole list (for scanner results that change daily).
* Switch members on/off, remove them, **Export CSV**.
* **Apply a template** to every symbol, with its own expiration/strike and schedule. **Check downloads**
  shows the daily impact first. Symbols without that page are skipped automatically.
* **Download every report of this watchlist now** collects everything immediately.
* A change made to one symbol's report on the Reports page becomes a per-symbol override.

## Templates (scope 7)

A template is one recipe for any symbol: the Barchart sub-page (`/{type}/quotes/{symbol}/<page>`),
the symbol types it applies to, what to collect (CSV, text, PNG), whether it has expiration/strike
options, the screenshot or text regions, and the default schedule. Create, edit and delete them on
**Templates** (a template in use cannot be deleted). They are stored in `config/templates.yaml`.

Supplied: Gamma Levels, Expected Move, Put Call Ratios, Options Flow, Unusual Options Activity,
Options Chain, Volatility Greeks (CSV) and Technical Chart (PNG).

## Add new report (scope 8)

For any other Barchart page, without code changes:

1. **Add new report** > name, category, page address.
2. **Collect**: Original CSV (uses a download), Text and tables (JSON), Screenshot (PNG), in any combination.
3. **Steps before collecting**, run in order: *Go to URL*, *Enter text / symbol*, *Click* (CSS selector or
   visible text), *Choose dropdown value*, *Select expiration (rule)*, *Wait for*, *Press key*, *Scroll to*.
   Several selectors can be given as `a || b` (the first found is used); a step can be marked optional.
4. **What to capture**: the screenshot region (CSS selector; if it matches several elements the picture
   covers all of them), the tables' regions, text blocks (values outside tables), or an unusual download link.
5. **Preview page** opens the page in the collector's browser and shows the dropdowns and their values,
   the tables found, and the screenshot - without using a download. Use it to find selectors.
6. Schedule, priority, on/off, then **Save report** or **Save and test now**.

Existing custom reports can be edited, duplicated, deleted and exported/imported as YAML (imports
arrive switched off). Reports are saved to `config/reports.yaml` under *CUSTOM*.

## Collection methods (scope 9)

* **CSV** - Barchart's own file, unchanged; checked for completeness, size, rows, columns and the wrong view.
* **Text and tables** - every table on the page (or in the chosen regions) with its heading, columns and
  rows, plus text blocks, saved as JSON with the source address, time and symbol. The supplied *Market Breadth*
  report captures NYSE/NASDAQ advancing/declining/unchanged issues and share volume, new highs/lows for 5-day,
  1-month, 3-month, 6-month, 52-week and YTD (overall and per exchange) and moving-average participation
  (5-200 day; today, yesterday, last week, last month).
* **Screenshot** - a PNG of the chosen region only (replaces the Snipping Tool).

Text and screenshots are not counted as downloads; if Barchart counts them, switch
*Text captures count as downloads* / *Screenshots count as downloads* on in Settings.

## Files

```
<data folder>\final\<category>\<report>\<view>\<date>\           general reports
<data folder>\final\symbols\<SYMBOL>\<report>\<view>\<date>\      symbol reports
    SPY_Gamma_Levels_20261201_1400.csv        Barchart's file
    SPY_Gamma_Levels_20261201_1400.json       text/table capture
    SPY_Gamma_Levels_20261201_1400.png        screenshot
    SPY_Gamma_Levels_20261201_1400.meta.json  sidecar: source, times (Eastern), symbol, view, expiration,
                                              methods, sizes, SHA-256 checksums, row count, columns
<data folder>\quarantine\<date>\    files that failed a check, with the reason and a screenshot
```
The name pattern is set in Settings (`{symbol}_{name}_{view}_{date}_{time}`). A file is never overwritten.
GCIP can also read the `catalog` table of `data\collector.db` (one row per capture, with every file).
Set **OneDrive folder** and/or **External folder** in Settings to get a copy of every file there; a failed copy
never stops collection and is retried every 5 minutes.

## The download allowance (scope 13)

Daily cap 250, of which the **reserve** (10) is kept for manual downloads. A download is reserved before
the click; a click whose outcome is unknown counts as used. When the budget runs short, lower-priority
reports are skipped first. Every change of schedule shows the planned downloads before it is saved.
Set the **allowance reset time** in Settings once confirmed with Barchart (default 00:00 Eastern).

## When Barchart needs you

On a login page, a security check (CAPTCHA) or an access message, the collector pauses (no download
used), notifies you, and brings its browser window to the front. Complete the step there; collection
resumes by itself within 30 seconds, or press *I've done it*.
