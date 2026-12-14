"""Page adapters isolate everything that depends on a Barchart page's layout.

Each adapter implements four steps: open, select_view, confirm_view, download.
On top of that every adapter can run configurable steps (scope 8), choose an
expiration and strike range (scope 5) and capture tables/text and screenshots
(scope 9).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ...config import BrowserSettings, Report

log = logging.getLogger(__name__)


class AdapterError(Exception):
    """A page did not behave as expected (button missing, view not applied, ...)."""


class ViewNotConfirmed(AdapterError):
    pass


class NothingToCollect(AdapterError):
    """The page has nothing matching the request (e.g. no 0 DTE expiration today).
    The job is skipped without using a download."""


# Reads every HTML table and Barchart data grid (whose cells live in a shadow root)
# inside the given regions, with the nearest heading above each one.
CAPTURE_JS = r"""([selectors, blocks]) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  // Rendered text of a node, following shadow roots and slots. Barchart's data grids keep each value in a
  // <text-binding> element whose text lives in its own shadow root, so innerText/textContent come back empty.
  const deepText = node => {
    if (node.nodeType === 3) return node.data;
    if (node.nodeType !== 1 && node.nodeType !== 11) return '';
    if (node.nodeType === 1) {
      if (/^(STYLE|SCRIPT|TEMPLATE)$/.test(node.tagName)) return '';
      if (node.isConnected && getComputedStyle(node).display === 'none') return '';   // not checkVisibility(): false for display:contents wrappers
      if (node.tagName === 'SLOT') return node.assignedNodes({flatten: true}).map(deepText).join(' ');
      if (node.shadowRoot) return deepText(node.shadowRoot);
    }
    return [...node.childNodes].map(deepText).join(' ');
  };
  const cellText = c => clean(c.innerText) || clean(deepText(c));
  const regions = selectors.length ? selectors.flatMap(s => [...document.querySelectorAll(s)]) : [document.body];
  const sections = [];
  for (const region of regions) {
    let heading = null, found = 0;
    const nodes = [region, ...region.querySelectorAll('h1,h2,h3,h4,h5,table,bc-data-grid')];
    for (const el of nodes) {
      const tag = el.tagName.toLowerCase();
      if (/^h[1-5]$/.test(tag)) { heading = clean(el.innerText); continue; }
      if (tag === 'table') {
        if (el.parentElement && el.parentElement.closest('table')) continue;   // nested table
        const rows = [...el.querySelectorAll('tr')].map(tr => [...tr.querySelectorAll('th,td')].map(c => clean(c.innerText)))
                       .filter(r => r.some(Boolean));
        if (!rows.length) continue;
        const first = el.querySelector('tr');
        const hasHead = !!el.querySelector('thead th') || (first && first.children.length > 0 &&
                        first.querySelectorAll('th').length === first.children.length);
        sections.push({heading, type: 'table', columns: hasHead ? rows[0] : null, rows: hasHead ? rows.slice(1) : rows});
        found++;
      } else if (tag === 'bc-data-grid') {
        const root = el.shadowRoot || el;
        const columns = [...root.querySelectorAll('._header_cell')].map(c => clean(c.textContent)).filter(Boolean);
        const rows = [...root.querySelectorAll('.row')].map(r => [...r.children].map(cellText))
                       .filter(r => r.some(Boolean));
        sections.push({heading, type: 'grid', columns, rows});
        found++;
      }
    }
    if (!found && region !== document.body) sections.push({heading, type: 'text', text: (region.innerText || '').trim()});
  }
  for (const sel of (blocks || [])) {
    for (const el of document.querySelectorAll(sel)) {
      const title = el.querySelector('.block-title, h1, h2, h3, h4');
      const lines = (el.innerText || '').split('\n').map(clean).filter(Boolean);
      sections.push({heading: title ? clean(title.innerText) : sel, type: 'text', text: lines.join('\n'), lines});
    }
  }
  const h1 = document.querySelector('h1');
  return {title: document.title, heading: h1 ? clean(h1.innerText) : null, url: location.href, sections};
}"""

SCREENSHOT_DEFAULT = ["bc-data-grid", ".bc-table-scrollable-inner", "table", ".highcharts-container", "main"]

EXPIRATION_JS = r"""() => { const re = /^\d{4}-\d{2}-\d{2}(-[a-z])?$/;
    for (const s of document.querySelectorAll('select')) {
      const vals = [...s.options].map(o => o.value);
      if (vals.length && vals.filter(v => re.test(v)).length >= Math.max(1, vals.length - 1))
        return {values: vals.filter(v => re.test(v)), current: s.value};
    } return null; }"""


def with_query(url: str, **params: str) -> str:
    parts = urlparse(url)
    q = dict(parse_qsl(parts.query, keep_blank_values=True))
    q.update(params)
    return urlunparse(parts._replace(query=urlencode(q)))


class PageAdapter:
    """Base adapter. Subclasses override the selectors or individual steps."""

    page_type = "base"

    DOWNLOAD_SELECTORS = [
        "[data-bc-download-button]",
        "a.toolbar-button.download",
        "a[class*='download']",
        "button:has-text('Download')",
    ]
    POPUP_SELECTORS = [
        "button:has-text('Accept All')",
        "button:has-text('Accept')",
        "button:has-text('I Agree')",
        "button:has-text('No Thanks')",
        "button:has-text('Not Now')",
        "button:has-text('Maybe Later')",
        "button[aria-label='Close']",
        "[role='dialog'] [aria-label='close']",
        ".ReactModal__Content [aria-label='Close']",
    ]
    TABLE_SELECTORS = [
        "bc-data-grid",
        "[data-ng-controller*='grid']",
        "table",
        "[role='grid']",
    ]

    def __init__(self, page, report: Report, settings: BrowserSettings):
        self.page = page
        self.report = report
        self.s = settings
        self.chosen_expiration: Optional[str] = None
        self.chosen_moneyness: Optional[str] = None

    # ---- step 1 -------------------------------------------------------------
    def url_for(self, view: str) -> str:
        if self.report.view_url_param:
            return with_query(self.report.url, viewName=self.report.view_param(view))
        return self.report.url

    def open(self, view: str) -> None:
        self.page.goto(self.url_for(view), wait_until="domcontentloaded",
                       timeout=self.s.page_timeout_seconds * 1000)
        try:
            self.page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass  # Barchart keeps streaming quotes; networkidle may never happen
        self.page.wait_for_timeout(int(self.s.settle_seconds * 1000))
        self.dismiss_popups()
        self.wait_for_table()
        self.run_steps()

    def wait_for_table(self) -> None:
        for sel in self.TABLE_SELECTORS:
            try:
                self.page.wait_for_selector(sel, timeout=8000, state="attached")
                return
            except Exception:
                continue
        log.warning("%s: no data table detected; continuing", self.report.id)

    def dismiss_popups(self) -> None:
        for _ in range(2):
            for sel in self.POPUP_SELECTORS:
                try:
                    loc = self.page.locator(sel)
                    for i in range(min(loc.count(), 3)):
                        item = loc.nth(i)
                        if item.is_visible():
                            item.click(timeout=1500)
                            self.page.wait_for_timeout(400)
                except Exception:
                    pass

    # ---- configurable steps (scope 8) ------------------------------------------
    def _fmt(self, text: Optional[str]) -> Optional[str]:
        if text is None:
            return None
        return text.replace("{symbol}", self.report.symbol or "")

    def _first(self, step):
        """The first selector of a step that is present on the page (or the visible text)."""
        for sel in step.selectors():
            loc = self.page.locator(self._fmt(sel))
            try:
                if loc.count():
                    return loc.first
            except Exception:
                continue
        if step.text:
            loc = self.page.get_by_text(self._fmt(step.text), exact=False)
            if loc.count():
                return loc.first
        return None

    def run_steps(self) -> None:
        for i, step in enumerate(self.report.steps, 1):
            try:
                self.run_step(step)
            except NothingToCollect:
                raise
            except Exception as e:
                if step.optional:
                    log.info("%s: optional step %d (%s) skipped: %s", self.report.id, i, step.action, e)
                    continue
                raise AdapterError(f"step {i} ({step.action}) failed: {e}")

    def run_step(self, step) -> None:
        pg, settle = self.page, int(self.s.settle_seconds * 1000)
        a = step.action
        if a == "goto":
            pg.goto(self._fmt(step.url), wait_until="domcontentloaded", timeout=self.s.page_timeout_seconds * 1000)
            pg.wait_for_timeout(settle)
            self.dismiss_popups()
            return
        if a == "wait":
            if step.selectors():
                last = None
                for sel in step.selectors():
                    try:
                        pg.wait_for_selector(self._fmt(sel), timeout=int((step.seconds or 15) * 1000))
                        return
                    except Exception as e:
                        last = e
                raise AdapterError(f"nothing matching {step.selectors()} appeared: {last}")
            pg.wait_for_timeout(int(step.seconds * 1000))
            return
        if a == "select_expiration":
            self.select_expiration(self._fmt(step.value))
            return
        if a == "press" and not step.selectors():
            pg.keyboard.press(step.value or "Enter")
            pg.wait_for_timeout(settle)
            return
        if a == "scroll" and not step.selectors() and not step.text:
            pg.mouse.wheel(0, 1200)
            pg.wait_for_timeout(800)
            return
        el = self._first(step)
        if el is None:
            raise AdapterError(f"element not found: {step.selectors() or step.text}")
        if a == "click":
            el.click(timeout=8000)
        elif a == "fill":
            el.fill(self._fmt(step.value), timeout=8000)
        elif a == "press":
            el.press(step.value or "Enter", timeout=8000)
        elif a == "scroll":
            el.scroll_into_view_if_needed(timeout=8000)
        elif a == "select":
            if step.value is not None:
                el.select_option(value=self._fmt(step.value), timeout=8000)
            else:
                el.select_option(label=self._fmt(step.label), timeout=8000)
        pg.wait_for_timeout(settle)

    # ---- expiration (scope 5) ----------------------------------------------------
    def expirations(self) -> Optional[dict]:
        return self.page.evaluate(EXPIRATION_JS)

    def select_expiration(self, rule: str) -> str:
        """Pick the expiration for a rule from the page's own list and load it. Because
        the list is read every time, rolling rules move on as contracts expire."""
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo
        from ...symbols import NoMatchingExpiration, pick_expiration
        exp = self.expirations()
        if not exp:
            raise AdapterError("this page has no expiration selector")
        today = _dt.now(ZoneInfo("America/New_York")).date()
        historical = str(self.report.params.get("historical", "")).lower() in ("1", "true", "yes")
        try:
            value = pick_expiration(exp["values"], rule, today, historical)
        except NoMatchingExpiration as e:
            raise NothingToCollect(str(e))
        if exp.get("current") != value:
            self.page.goto(with_query(self.page.url, expiration=value), wait_until="domcontentloaded",
                           timeout=self.s.page_timeout_seconds * 1000)
            self.page.wait_for_timeout(int(self.s.settle_seconds * 1000))
            self.dismiss_popups()
            self.wait_for_table()
        self.chosen_expiration = value
        return value

    # ---- strike range ------------------------------------------------------------
    def select_moneyness(self, wanted: str) -> str:
        """Choose the strike range in select[name=moneyness]: an option value ('allRows', '20')
        or a number of strikes matched against values such as le(nearestToLast,20)."""
        sel = self.page.locator('select[name="moneyness"]')
        if not sel.count():
            raise AdapterError("this page has no strike-range selector")
        opts = sel.first.evaluate("s => [...s.options].map(o => [o.value, o.text.trim()])")
        w = str(wanted).strip().lower()
        pick = next((v for v, _ in opts if v.lower() == w), None) or \
            next((v for v, _ in opts if re.search(rf"[,(]\s*{re.escape(w)}\)?$", v.lower())), None) or \
            next((v for v, lbl in opts if w in lbl.lower()), None)
        if pick is None and w in ("all", "allrows", "show all"):
            pick = next((v for v, lbl in opts if "all" in lbl.lower()), None)
        if pick is None:
            raise AdapterError(f"strike range {wanted!r} not offered; choices: {[lbl for _, lbl in opts]}")
        if sel.first.input_value() != pick:
            sel.first.select_option(value=pick, timeout=8000)
            self.page.wait_for_timeout(int(self.s.settle_seconds * 1000))
            self.wait_for_table()
        self.chosen_moneyness = pick
        return pick

    # ---- steps 2 and 3 ------------------------------------------------------
    # Barchart list pages carry a native <select name="viewName"> whose values are
    # main, technical, performance, movingAverages, fundamental, tile, extended.
    # Pages without that selector (e.g. Unusual Options Activity) have one view only.
    VIEW_SELECT = 'select[name="viewName"]'

    def current_view_value(self) -> Optional[str]:
        try:
            return self.page.evaluate(
                "(sel) => { const s = document.querySelector(sel); return s ? s.value : null; }", self.VIEW_SELECT)
        except Exception:
            return None

    def select_view(self, view: str) -> None:
        """The view is normally applied by ?viewName= in open(). If the page shows a
        different view, choose it in the view selector."""
        want = self.report.view_param(view)
        current = self.current_view_value()
        if current is None:
            if view != "main":
                raise ViewNotConfirmed(f"this page has no view selector, so the '{view}' view does not exist")
            return
        if current == want:
            return
        try:
            self.page.locator(self.VIEW_SELECT).first.select_option(value=want, timeout=5000)
        except Exception as e:
            raise AdapterError(f"could not switch to view {self.report.view_label(view)!r}: {e}")
        self.page.wait_for_timeout(int(self.s.settle_seconds * 1000))
        self.wait_for_table()

    def confirm_view(self, view: str) -> str:
        """'confirmed' when the selector shows the wanted view; 'single_view' for pages
        without a selector (main only). Raises ViewNotConfirmed on a mismatch."""
        current = self.current_view_value()
        if current is None:
            if view == "main":
                return "single_view"
            raise ViewNotConfirmed(f"this page has no view selector, so the '{view}' view does not exist")
        want = self.report.view_param(view)
        if current != want:
            raise ViewNotConfirmed(f"page shows view {current!r}, expected {want!r}")
        return "confirmed"

    # ---- step 4 -------------------------------------------------------------
    def find_download_button(self):
        if self.report.capture.download_selector:
            loc = self.page.locator(self.report.capture.download_selector)
            return (loc.first, self.report.capture.download_selector) if loc.count() else (None, None)
        for sel in self.DOWNLOAD_SELECTORS:
            loc = self.page.locator(sel)
            try:
                n = loc.count()
            except Exception:
                continue
            for i in range(min(n, 10)):
                item = loc.nth(i)
                try:
                    if item.is_visible():
                        return item, sel
                except Exception:
                    continue
        return None, None

    def download(self, dest_for: Callable[[str], Path], on_click: Callable[[], None]) -> Path:
        """Click the download button and save the file to dest_for(suggested_name).
        on_click() is called immediately before the click (the quota is then spent)."""
        button, sel = self.find_download_button()
        if button is None:
            raise AdapterError("download button not found")
        try:
            if button.is_disabled():
                raise AdapterError("download button is disabled")
        except AdapterError:
            raise
        except Exception:
            pass
        with self.page.expect_download(timeout=self.s.download_timeout_seconds * 1000) as info:
            on_click()
            button.click()
        dl = info.value
        failure = dl.failure()
        if failure:
            raise AdapterError(f"browser reported download failure: {failure}")
        dest = dest_for(dl.suggested_filename or "download.csv")
        dl.save_as(str(dest))
        return dest

    # ---- text and screenshot capture (scope 9) ---------------------------------------
    def capture_text(self) -> dict:
        c = self.report.capture
        data = self.page.evaluate(CAPTURE_JS, [list(c.text_selectors), list(c.text_blocks)])
        if not any(s.get("rows") or s.get("text") for s in data["sections"]):
            where = f" in {self.report.capture.text_selectors}" if self.report.capture.text_selectors else ""
            raise AdapterError("no table or text found to capture" + where)
        return data

    def capture_png(self) -> tuple[bytes, str]:
        """Screenshot of the configured region (or the main data area). If the region's
        selector matches several elements (e.g. every table of a breadth page), the
        picture covers all of them. Returns (png, region)."""
        custom = self.report.capture.screenshot_selector
        for sel in ([custom] if custom else SCREENSHOT_DEFAULT):
            loc = self.page.locator(sel)
            try:
                boxes = []
                for i in range(min(loc.count(), 30)):
                    item = loc.nth(i)
                    if item.is_visible():
                        b = item.evaluate("e => { const r = e.getBoundingClientRect(); "
                                          "return {x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height}; }")
                        if b["w"] > 2 and b["h"] > 2:
                            boxes.append(b)
                    if not custom and boxes:
                        break               # default region: the first data area only
                if not boxes:
                    continue
                pad = 8
                x0 = max(0, min(b["x"] for b in boxes) - pad)
                y0 = max(0, min(b["y"] for b in boxes) - pad)
                x1 = max(b["x"] + b["w"] for b in boxes) + pad
                y1 = min(max(b["y"] + b["h"] for b in boxes) + pad, y0 + 12000)   # keep huge pages sane
                png = self.page.screenshot(full_page=True, clip={"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0},
                                           timeout=20000)
                return png, sel + (f" ({len(boxes)} elements)" if len(boxes) > 1 else "")
            except Exception as e:
                log.info("%s: screenshot of %s failed: %s", self.report.id, sel, e)
                continue
        if custom:
            raise AdapterError(f"screenshot region {custom!r} not found")
        return self.page.screenshot(full_page=False), "viewport"

    def screenshot(self) -> Optional[bytes]:
        try:
            return self.page.screenshot(full_page=False)
        except Exception:
            return None
