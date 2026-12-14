# Known limitations

* **Barchart's page layout.** Page steps, the download button, view and expiration selectors and capture regions
  follow Barchart's current pages. If Barchart changes a page, that report fails with a clear reason (and a
  screenshot in quarantine); fix it with *Preview page* and the report's steps or selectors - no code change.
* **Allowance rules.** Barchart's reset time and whether text reads and screenshots count are not published; they are
  settings (`quota.reset_time`, `quota.text_counts`, `quota.screenshot_counts`). Downloads made by hand on the Barchart
  website are not seen by the collector; keep the reserve for them.
* **Per-symbol availability** comes from the links on the symbol's Barchart overview page at lookup time (cached 7 days;
  *look up again* refreshes it).
* **Templates checked on the live site** (2 Dec 2026, SPY/NVDA): the 7 options templates and Technical Chart. Other
  templates you create are marked unverified until tested.
* **Expirations**: one expiration per report. To collect several, add the template once per rule (e.g. `weekly` and
  `monthly`). Calls/puts are both on Barchart's chain pages; filter them in GCIP.
* **Symbol pages have one view** (`main`). General list pages keep their views (Main, Technical, ...).
* **Futures**: a rolling front month is written `ES*0`; a specific contract `ESZ26`.
* **Grid text capture**: Barchart's data grids are best collected as CSV; text capture of grids reads the rows that are
  rendered on screen.
* **Screenshots** show the page as Barchart renders it at 1600x1000; very long regions are cut at 12,000 pixels.
* **Installer**: a PowerShell installer (`Install.cmd`) that needs Python 3.11+ (offered through winget). There is no
  signed single-file .exe, on purpose: unsigned packed executables are often flagged by antivirus.
* **Collection needs the PC on and the user logged in** (the browser must be able to show Barchart's login/CAPTCHA).
* **Initial report inventory**: 81 general reports are registered (5 switched on and verified); the rest are marked
  unverified until a first download is checked. The final list is to be agreed before acceptance (scope 11).
