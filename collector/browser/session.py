"""Browser session: one persistent Chromium profile driven by Playwright.

All methods must be called from the thread that called start() (Playwright's
sync API is not thread-safe). The worker thread owns this object.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from ..config import BrowserSettings, Report
from .adapters import AdapterError, adapter_for
from .guard import GuardResult, check_page

log = logging.getLogger(__name__)


class BrowserDriver:
    """Interface used by the worker. The real implementation is PlaywrightDriver;
    tests use a fake."""

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def restart(self) -> None:
        self.stop()
        self.start()
    def healthy(self) -> bool: return True
    def open_report(self, report: Report, view: str) -> GuardResult: ...
    def prepare_view(self, report: Report, view: str) -> str: ...
    def download(self, report: Report, view: str, dest_for: Callable[[str], Path],
                 on_click: Callable[[], None]) -> Path: ...
    def check_guard(self) -> GuardResult: ...
    def screenshot(self) -> Optional[bytes]: return None
    def bring_to_front(self) -> None: ...
    def open_url(self, url: str) -> None: ...
    def run_task(self, fn):
        """Run fn(page) on the browser (used for symbol lookups and previews)."""
        return fn(None)
    def capture_text(self, report: Report, view: str) -> dict: ...
    def capture_png(self, report: Report, view: str) -> tuple: ...
    def current_url(self) -> Optional[str]: return None


class PlaywrightDriver(BrowserDriver):
    def __init__(self, settings: BrowserSettings, profile_dir: Path, downloads_dir: Path):
        self.s = settings
        self.profile_dir = Path(profile_dir)
        self.downloads_dir = Path(downloads_dir)
        self._pw = None
        self._ctx = None
        self._page = None
        self._adapter = None

    # ---- lifecycle --------------------------------------------------------
    def start(self) -> None:
        from playwright.sync_api import sync_playwright
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.s.headless,
            accept_downloads=True,
            downloads_path=str(self.downloads_dir),
            viewport={"width": 1600, "height": 1000},
        )
        self._ctx.set_default_timeout(self.s.page_timeout_seconds * 1000)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        log.info("browser started (profile %s)", self.profile_dir)

    def stop(self) -> None:
        for closer in (lambda: self._ctx and self._ctx.close(), lambda: self._pw and self._pw.stop()):
            try:
                closer()
            except Exception:
                pass
        self._pw = self._ctx = self._page = self._adapter = None

    def healthy(self) -> bool:
        try:
            if self._page is None or self._page.is_closed():
                return False
            self._page.evaluate("() => 1")
            return True
        except Exception:
            return False

    @property
    def page(self):
        if self._page is None or self._page.is_closed():
            self._page = self._ctx.new_page()
        return self._page

    # ---- job steps ----------------------------------------------------------
    def open_report(self, report: Report, view: str) -> GuardResult:
        self._adapter = adapter_for(report.page_type)(self.page, report, self.s)
        self._adapter.open(view)
        return check_page(self.page)

    def prepare_view(self, report: Report, view: str) -> str:
        if self._adapter is None:
            raise AdapterError("open_report must be called first")
        self._adapter.select_view(view)
        return self._adapter.confirm_view(view)

    def download(self, report: Report, view: str, dest_for: Callable[[str], Path],
                 on_click: Callable[[], None]) -> Path:
        if self._adapter is None:
            raise AdapterError("open_report must be called first")
        return self._adapter.download(dest_for, on_click)

    def check_guard(self) -> GuardResult:
        return check_page(self.page)

    def capture_text(self, report: Report, view: str) -> dict:
        if self._adapter is None:
            raise AdapterError("open_report must be called first")
        return self._adapter.capture_text()

    def capture_png(self, report: Report, view: str) -> tuple:
        if self._adapter is None:
            raise AdapterError("open_report must be called first")
        return self._adapter.capture_png()

    def current_url(self) -> Optional[str]:
        try:
            return self.page.url
        except Exception:
            return None

    def screenshot(self) -> Optional[bytes]:
        try:
            return self.page.screenshot(full_page=False)
        except Exception:
            return None

    def bring_to_front(self) -> None:
        try:
            self.page.bring_to_front()
        except Exception:
            pass

    def open_url(self, url: str) -> None:
        self.page.goto(url, wait_until="domcontentloaded")

    def run_task(self, fn):
        self._adapter = None          # the page is about to change
        return fn(self.page)

    def reload(self) -> None:
        try:
            self.page.reload(wait_until="domcontentloaded")
        except Exception:
            pass
