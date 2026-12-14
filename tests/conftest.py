from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import pytest

from collector.browser.adapters import AdapterError
from collector.browser.guard import GuardResult, GuardState
from collector.browser.session import BrowserDriver
from collector.config import Register, Report, Settings

MAIN_CSV = "Symbol,Price,Type,Strike,Exp Date,Volume,Open Int\nAAPL,190.1,Call,200,2026-12-18,5000,1200\nMSFT,410,Put,400,2026-12-18,3000,800\n\"Downloaded from Barchart.com as of 12-01-2026 10:15am CST\"\n"
TECH_CSV = "Symbol,Price,IV,Delta,Gamma,Theta\nAAPL,190.1,25%,0.41,0.02,-0.05\nMSFT,410,22%,-0.38,0.01,-0.04\n"


def make_png(w: int = 400, h: int = 200) -> bytes:
    import io, random
    from PIL import Image
    img = Image.new("RGB", (w, h))
    img.putdata([(random.randrange(256), random.randrange(256), random.randrange(256)) for _ in range(w * h)])
    buf = io.BytesIO(); img.save(buf, "PNG"); return buf.getvalue()


def make_report(**kw) -> Report:
    base = dict(id="uoa_stocks", name="UOA Stocks", asset_class="options",
                url="https://www.barchart.com/options/unusual-activity/stocks",
                views=["main", "technical"],
                schedule={"every": "15m", "window": "09:45-16:15", "days": "trading"},
                priority=1, enabled=True, verified=True)
    base.update(kw)
    return Report.model_validate(base)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings.model_validate({
        "data_root": str(tmp_path / "data"),
        "database": str(tmp_path / "collector.db"),
        "log_dir": str(tmp_path / "logs"),
        "session_poll_seconds": 0,
        "browser": {"min_gap_seconds": 0},
        "notifications": {"windows_toast": False},
        "validation": {"min_bytes": 20},
        "retry": {"max_attempts": 2, "backoff_seconds": [0, 0], "circuit_breaker_failures": 3},
    })


@pytest.fixture
def service(tmp_path: Path, settings):
    from collector.service import Service
    cfg = tmp_path / "config"
    cfg.mkdir()
    reg = Register(reports=[make_report(), make_report(id="etf", name="ETF", views=["main"], priority=3)])
    from collector.config import save_register
    save_register(reg, cfg)
    svc = Service(cfg, settings=settings, register=reg)
    yield svc
    svc.stop_event.set()
    svc.db.close()


class FakeDriver(BrowserDriver):
    """Scriptable stand-in for the Playwright driver."""

    def __init__(self):
        self.started = 0
        self.files: dict[str, str] = {"main": MAIN_CSV, "technical": TECH_CSV}
        self.open_guard = GuardResult(GuardState.OK)
        self.guard_sequence: list[GuardResult] = []
        self.fail_download: Optional[Exception] = None
        self.fail_after_click = False
        self.clicks = 0
        self.view_status = "confirmed"
        self.text_capture = {"title": "Momentum", "heading": "Stock Market Momentum", "url": "https://www.barchart.com/stocks/momentum",
                             "sections": [{"heading": "Summary Of Stocks With New Highs And Lows", "type": "table",
                                           "columns": ["", "5-Day", "1-Month"], "rows": [["New Highs", "2,282", "364"]]}]}
        self.png = make_png()
        self.nothing_to_collect = None

    def start(self): self.started += 1
    def stop(self): pass
    def healthy(self): return True
    def bring_to_front(self): pass

    def open_report(self, report, view):
        return self.open_guard

    def prepare_view(self, report, view):
        return self.view_status

    def download(self, report, view, dest_for: Callable[[str], Path], on_click):
        if self.fail_download and not self.fail_after_click:
            raise self.fail_download
        on_click()
        self.clicks += 1
        if self.fail_download:
            raise self.fail_download
        dest = dest_for("unusual-activity.csv")
        dest.write_text(self.files[view], encoding="utf-8")
        return dest

    def capture_text(self, report, view):
        if self.nothing_to_collect:
            from collector.browser.adapters import NothingToCollect
            raise NothingToCollect(self.nothing_to_collect)
        return self.text_capture

    def capture_png(self, report, view):
        return self.png, "bc-data-grid"

    def current_url(self):
        return "https://www.barchart.com/test"

    def check_guard(self):
        if self.guard_sequence:
            return self.guard_sequence.pop(0)
        return GuardResult(GuardState.OK)


@pytest.fixture
def driver():
    return FakeDriver()


@pytest.fixture
def worker(service, driver):
    from collector.worker import Worker
    w = Worker(service, driver)
    w.ensure_browser()
    return w


def et(svc, y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=svc.calendar.tz)
