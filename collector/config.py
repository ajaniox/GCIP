"""Configuration: settings.yaml and the report register (reports.yaml).

Both files are validated on load so that a mistake is reported immediately,
not in the middle of a trading day.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, time
from pathlib import Path
from typing import Literal, Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = PROJECT_ROOT / "config"

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
VIEW_ID_RE = re.compile(r"^[a-z0-9_]+$")
REPORT_ID_RE = re.compile(r"^[a-z0-9_]+$")


class ConfigError(Exception):
    """Raised when settings.yaml or reports.yaml is invalid."""


def parse_hhmm(value: str) -> time:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m:
        raise ValueError(f"time must be HH:MM, got {value!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"invalid time {value!r}")
    return time(h, mi)


def parse_minutes(value: Union[str, int]) -> int:
    """'15m' -> 15, '1h' -> 60, 30 -> 30, '+30m' -> 30."""
    if isinstance(value, int):
        return value
    m = re.fullmatch(r"\+?(\d+)\s*([mh]?)", str(value).strip().lower())
    if not m:
        raise ValueError(f"duration must look like 15m or 1h, got {value!r}")
    n = int(m.group(1))
    return n * 60 if m.group(2) == "h" else n


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
class QuotaSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily_cap: int = Field(250, ge=1)
    safety_reserve: int = Field(10, ge=0)
    reset_time: str = "00:00"          # local time (in `timezone`) when Barchart's counter resets
    count_each_view: bool = True       # documentation only: each view download is one download
    text_counts: bool = False          # does reading a page's text count as a download? (believed: no)
    screenshot_counts: bool = False    # does a screenshot count as a download? (believed: no)

    @field_validator("reset_time")
    @classmethod
    def _rt(cls, v: str) -> str:
        parse_hhmm(v)
        return v

    @model_validator(mode="after")
    def _reserve_below_cap(self):
        if self.safety_reserve >= self.daily_cap:
            raise ValueError("safety_reserve must be smaller than daily_cap")
        return self


class BrowserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_dir: str = "browser_profiles/barchart"
    headless: bool = False
    page_timeout_seconds: int = 60
    download_timeout_seconds: int = 90
    settle_seconds: float = 4.0         # wait after load for the table to render
    min_gap_seconds: float = 25.0       # polite pause between downloads
    restart_after_jobs: int = 200       # recycle the browser periodically
    idle_close_minutes: int = 10        # close the browser when idle this long (frees ~1 GB); 0 = keep open


class RetrySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_attempts: int = Field(2, ge=1)
    backoff_seconds: list[int] = [60, 180]
    circuit_breaker_failures: int = Field(3, ge=1)
    circuit_breaker_cooldown_minutes: int = 60


class ValidationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_bytes: int = 100
    min_rows: int = 1
    on_schema_change: Literal["alert", "quarantine"] = "alert"


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    windows_toast: bool = True
    webhook_url: Optional[str] = None    # e.g. an ntfy.sh topic URL for phone push
    outbox_dir: Optional[str] = None     # JSON files for the GCIP notification service
    low_quota_warning: int = 25          # warn when remaining downloads drop below this


FILENAME_TOKENS = ("symbol", "name", "report_id", "view", "date", "time", "seconds")


def file_label_from(text: str) -> str:
    """'Unusual Options Activity - Stocks' -> 'Unusual_Options_Activity_Stocks';
    'moving_averages' -> 'Moving_Averages'. Keeps capitals such as IV and ETF."""
    words = re.findall(r"[A-Za-z0-9]+", text or "")
    return "_".join(w[:1].upper() + w[1:] for w in words)


class StorageSettings(BaseModel):
    """File naming and extra destinations. Files are always published under data_root
    first; extra destinations get a copy, and a failed copy never stops collection."""
    model_config = ConfigDict(extra="forbid")
    # Tokens: {symbol} {name} {report_id} {view} {date} {time} {seconds}. Empty tokens
    # (no symbol; view "main") are dropped together with their separator.
    filename_pattern: str = "{symbol}_{name}_{view}_{date}_{time}"
    onedrive_dir: Optional[str] = None    # a folder inside your synced OneDrive
    external_dir: Optional[str] = None    # e.g. an external drive

    @field_validator("filename_pattern")
    @classmethod
    def _pattern(cls, v: str) -> str:
        names = set(re.findall(r"\{(\w+)\}", v))
        unknown = names - set(FILENAME_TOKENS)
        if unknown:
            raise ValueError(f"unknown token(s) {sorted(unknown)}; use {list(FILENAME_TOKENS)}")
        if not ({"name", "report_id"} & names) or "date" not in names:
            raise ValueError("filename_pattern needs {name} or {report_id}, and {date}")
        if re.search(r'[\\/:*?"<>|]', re.sub(r"\{\w+\}", "", v)):
            raise ValueError("filename_pattern contains characters Windows does not allow")
        return v


class ApiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: Literal["127.0.0.1", "localhost"] = "127.0.0.1"
    port: int = 8765


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: str = "America/New_York"
    data_root: str = "Downloads"           # relative = inside the project folder
    database: str = "data/collector.db"
    log_dir: str = "logs"
    scheduler_tick_seconds: int = 30
    session_poll_seconds: int = 30
    quarantine_retention_days: int = 30
    quota: QuotaSettings = QuotaSettings()
    browser: BrowserSettings = BrowserSettings()
    retry: RetrySettings = RetrySettings()
    validation: ValidationSettings = ValidationSettings()
    notifications: NotificationSettings = NotificationSettings()
    storage: StorageSettings = StorageSettings()
    api: ApiSettings = ApiSettings()

    # Resolved absolute paths (relative paths are relative to the project root)
    def path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def data_root_path(self) -> Path:
        return self.path(self.data_root)

    @property
    def database_path(self) -> Path:
        return self.path(self.database)

    @property
    def log_path(self) -> Path:
        return self.path(self.log_dir)

    @property
    def profile_path(self) -> Path:
        return self.path(self.browser.profile_dir)


# --------------------------------------------------------------------------
# Report register
# --------------------------------------------------------------------------
# Named windows (Eastern time). A window whose end is before its start runs past
# midnight into the next day (e.g. overnight).
SESSION_WINDOWS = {
    "premarket": "04:00-09:30",
    "regular": "09:30-16:00",
    "after_hours": "16:00-20:00",
    "overnight": "20:00-04:00",
    "extended": "04:00-20:00",
}


class Schedule(BaseModel):
    """Exactly one of: every (+window), at, pre_market, post_close, manual.

    `month_days` optionally limits any schedule to certain days of the month
    (1..31, -1 = last day of the month), for monthly collection."""
    model_config = ConfigDict(extra="forbid")
    every: Optional[Union[str, int]] = None
    window: Optional[str] = None
    at: Optional[Union[str, list[str]]] = None
    pre_market: Optional[str] = None        # alias for `at`, documents intent
    post_close: Optional[Union[str, int]] = None   # minutes after the actual session close, e.g. "+30m"
    manual: bool = False                    # never scheduled; Download Now only
    days: Union[Literal["trading", "weekdays", "daily"], list[str]] = "trading"
    month_days: Optional[list[int]] = None
    max_delay_minutes: Optional[int] = None  # how late a slot may still run (default: interval or 720)

    @model_validator(mode="after")
    def _check(self):
        kinds = [k for k in ("every", "at", "pre_market", "post_close") if getattr(self, k) is not None]
        if self.manual:
            kinds.append("manual")
        if len(kinds) != 1:
            raise ValueError("schedule needs exactly one of: every, at, pre_market, post_close, manual")
        if self.every is not None:
            n = parse_minutes(self.every)
            if n < 5:
                raise ValueError("every must be at least 5 minutes")
            if not self.window:
                raise ValueError("every needs a window, e.g. window: \"09:45-16:15\" or window: regular")
        if self.window:
            if self.every is None:
                raise ValueError("window is only used with every")
            if self.window.strip().lower() in SESSION_WINDOWS:
                self.window = self.window.strip().lower()
            else:
                parts = self.window.split("-")
                if len(parts) != 2:
                    raise ValueError(f"window must be HH:MM-HH:MM or one of {sorted(SESSION_WINDOWS)}")
                a, b = parse_hhmm(parts[0]), parse_hhmm(parts[1])
                if b == a:
                    raise ValueError("window start and end must differ")
        for t in self.at_times():
            parse_hhmm(t)
        if self.post_close is not None:
            parse_minutes(self.post_close)
        if isinstance(self.days, list):
            bad = [d for d in self.days if d.lower() not in WEEKDAYS]
            if bad or not self.days:
                raise ValueError(f"days must be trading, weekdays, daily or a list of {WEEKDAYS}")
            self.days = [d.lower() for d in self.days]
        if self.month_days is not None:
            if not self.month_days or any(not (1 <= d <= 31 or d == -1) for d in self.month_days):
                raise ValueError("month_days must be a list of 1..31 or -1 (last day of the month)")
        return self

    def at_times(self) -> list[str]:
        if self.at is not None:
            return [self.at] if isinstance(self.at, str) else list(self.at)
        if self.pre_market is not None:
            return [self.pre_market]
        return []

    @property
    def interval_minutes(self) -> Optional[int]:
        return parse_minutes(self.every) if self.every is not None else None

    @property
    def window_times(self) -> Optional[tuple[time, time]]:
        """(start, end). end <= start means the window ends the next day."""
        if not self.window:
            return None
        a, b = SESSION_WINDOWS.get(self.window, self.window).split("-")
        return parse_hhmm(a), parse_hhmm(b)

    @property
    def window_crosses_midnight(self) -> bool:
        w = self.window_times
        return bool(w) and w[1] <= w[0]

    @property
    def post_close_minutes(self) -> Optional[int]:
        return parse_minutes(self.post_close) if self.post_close is not None else None

    def describe(self) -> str:
        if self.manual:
            return "manual only"
        if self.every is not None:
            n = self.interval_minutes
            every = f"{n // 60}h" if n % 60 == 0 else f"{n}m"
            s = f"every {every}, {self.window}"
        elif self.post_close is not None:
            s = f"{self.post_close_minutes}m after close"
        else:
            s = "at " + ", ".join(self.at_times())
        d = self.days if isinstance(self.days, str) else ",".join(self.days)
        if self.month_days:
            md = ",".join("last" if x == -1 else str(x) for x in self.month_days)
            d += f"; day {md} of month"
        return f"{s} ({d})"


METHODS = ("csv", "text", "png")
STEP_ACTIONS = ("goto", "click", "select", "fill", "press", "wait", "scroll", "select_expiration")


class Step(BaseModel):
    """One page action, run in order before collecting (scope 8).

    goto {url}; click {selector | text}; select {selector, value | label}; fill {selector, value};
    press {selector?, value: key}; wait {selector | seconds}; scroll {selector?};
    select_expiration {value: rule}. `value`, `url` and `text` may contain {symbol}.
    `selector` may be a list: the first one found is used. `optional: true` ignores a miss."""
    model_config = ConfigDict(extra="forbid")
    action: Literal["goto", "click", "select", "fill", "press", "wait", "scroll", "select_expiration"]
    selector: Optional[Union[str, list[str]]] = None
    text: Optional[str] = None
    value: Optional[str] = None
    label: Optional[str] = None
    url: Optional[str] = None
    seconds: Optional[float] = None
    optional: bool = False

    @model_validator(mode="after")
    def _check(self):
        need = {"goto": ("url",), "fill": ("selector", "value"), "select": ("selector",),
                "select_expiration": ("value",)}.get(self.action, ())
        missing = [k for k in need if getattr(self, k) in (None, "", [])]
        if missing:
            raise ValueError(f"step '{self.action}' needs {', '.join(missing)}")
        if self.action == "click" and not (self.selector or self.text):
            raise ValueError("step 'click' needs a selector or text")
        if self.action == "select" and not (self.value or self.label):
            raise ValueError("step 'select' needs a value or label")
        if self.action == "wait" and not (self.selector or self.seconds):
            raise ValueError("step 'wait' needs a selector or seconds")
        if self.url and not self.url.startswith("https://www.barchart.com/"):
            raise ValueError("goto url must start with https://www.barchart.com/")
        return self

    def selectors(self) -> list[str]:
        if not self.selector:
            return []
        return [self.selector] if isinstance(self.selector, str) else list(self.selector)


class CaptureSpec(BaseModel):
    """What the text and screenshot methods capture (scope 9)."""
    model_config = ConfigDict(extra="forbid")
    text_selectors: list[str] = []        # page regions to read tables from; empty = every data table on the page
    text_blocks: list[str] = []           # regions saved as text lines too (values that are not in tables)
    screenshot_selector: Optional[str] = None   # region to save as PNG; empty = the main data area
    download_selector: Optional[str] = None     # if the page's download link is unusual


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    description: str = ""                 # shown as a tooltip and on the edit page
    asset_class: str
    url: str
    page_type: str = "screener_table"
    views: list[str] = ["main"]
    view_labels: dict[str, str] = {}      # view id -> text shown in Barchart's dropdown, if it differs
    view_params: dict[str, str] = {}      # view id -> Barchart's viewName value, if it differs from the defaults
    view_url_param: bool = True           # select the view with ?viewName=<value> in the URL
    views_share_columns: bool = False     # views differ by date/filter, not columns (skips the wrong-view column check)
    schedule: Schedule
    priority: int = Field(3, ge=1, le=9)
    enabled: bool = True
    email_covered: bool = False
    verified: bool = False                # set true once checked on the live site
    expected_min_rows: Optional[int] = None
    notes: str = ""
    symbol: Optional[str] = None          # instrument this report is for, if any (used in file names)
    file_label: Optional[str] = None      # name used in file names; default: derived from `name`
    methods: list[Literal["csv", "text", "png"]] = ["csv"]   # what to collect (scope 9)
    params: dict[str, str] = {}           # e.g. expiration: weekly, moneyness: "20"
    steps: list[Step] = []                # page actions before collecting (page_type: steps)
    capture: CaptureSpec = CaptureSpec()
    template: Optional[str] = None        # template this report was made from (symbol reports)
    source: Literal["register", "symbol"] = "register"   # symbol reports are generated, not in reports.yaml

    @field_validator("methods")
    @classmethod
    def _methods(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one collection method (csv, text, png) is required")
        if len(set(v)) != len(v):
            raise ValueError("methods must not repeat")
        return v

    @property
    def collects_csv(self) -> bool:
        return "csv" in self.methods

    @property
    def label(self) -> str:
        """File-name form of the report name: 'Unusual Options Activity - Stocks' ->
        'Unusual_Options_Activity_Stocks'."""
        return file_label_from(self.file_label or self.name)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not REPORT_ID_RE.match(v):
            raise ValueError("id may only contain lowercase letters, digits and _")
        return v

    @field_validator("asset_class")
    @classmethod
    def _ac(cls, v: str) -> str:
        if not REPORT_ID_RE.match(v):
            raise ValueError("asset_class may only contain lowercase letters, digits and _")
        return v

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.startswith("https://www.barchart.com/"):
            raise ValueError("url must start with https://www.barchart.com/")
        return v

    @field_validator("views")
    @classmethod
    def _views(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one view is required")
        for x in v:
            if not VIEW_ID_RE.match(x):
                raise ValueError(f"view {x!r} may only contain lowercase letters, digits and _")
        if len(set(v)) != len(v):
            raise ValueError("views must not repeat")
        return v

    @property
    def active(self) -> bool:
        return self.enabled and not self.email_covered

    def view_label(self, view: str) -> str:
        return self.view_labels.get(view, BARCHART_VIEW_LABELS.get(view, view.replace("_", " ").title()))

    def view_param(self, view: str) -> str:
        """Value of Barchart's <select name="viewName"> for this view."""
        return self.view_params.get(view, BARCHART_VIEW_PARAMS.get(view, view))


# Barchart's view selector values (checked on the live site, 30 Nov 2026).
BARCHART_VIEW_PARAMS = {
    "main": "main", "technical": "technical", "performance": "performance",
    "moving_averages": "movingAverages", "fundamental": "fundamental",
    "mini_chart": "tile", "pre_post_market": "extended",
}
BARCHART_VIEW_LABELS = {
    "main": "Main View", "technical": "Technical", "performance": "Performance",
    "moving_averages": "Moving Averages", "fundamental": "Fundamental",
    "mini_chart": "Mini-Chart View", "pre_post_market": "Pre-Post Market",
}


class Register(BaseModel):
    reports: list[Report]

    @model_validator(mode="after")
    def _unique(self):
        ids = [r.id for r in self.reports]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"duplicate report ids: {sorted(dup)}")
        return self

    def get(self, report_id: str) -> Optional[Report]:
        return next((r for r in self.reports if r.id == report_id), None)


# --------------------------------------------------------------------------
# Report templates (scope 3, 4, 7): one recipe, any symbol
# --------------------------------------------------------------------------
ASSET_TYPES = ("stock", "etf", "index", "future", "forex", "crypto")
SYMBOL_PAGE_URL = "https://www.barchart.com/{asset_path}/quotes/{symbol}/{page}"


class Template(BaseModel):
    """A reusable report for any symbol, e.g. 'Gamma Exposure for {symbol}'.

    `page` is the symbol's sub-page on Barchart (/{asset_path}/quotes/{symbol}/{page});
    a template is offered for a symbol only if that page is linked from the symbol's
    overview, so unavailable reports are shown as such instead of guessed."""
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    description: str = ""
    category: str = "options"             # options | technical | fundamental | futures | news | other
    page: Optional[str] = None            # sub-page, e.g. gamma-exposure
    url: Optional[str] = None             # or a full URL pattern with {symbol} / {asset_path}
    asset_types: list[str] = list(ASSET_TYPES)
    page_type: str = "symbol_page"
    views: list[str] = ["main"]
    view_labels: dict[str, str] = {}
    view_params: dict[str, str] = {}
    methods: list[Literal["csv", "text", "png"]] = ["csv"]
    supports: list[Literal["expiration", "moneyness"]] = []
    params: dict[str, str] = {}           # defaults, e.g. expiration: nearest
    steps: list[Step] = []
    capture: CaptureSpec = CaptureSpec()
    schedule: Schedule = Schedule(manual=True)
    priority: int = Field(3, ge=1, le=9)
    file_label: Optional[str] = None
    verified: bool = False
    notes: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not REPORT_ID_RE.match(v) or "__" in v:
            raise ValueError("template id may only contain lowercase letters, digits and single _")
        return v

    @field_validator("asset_types")
    @classmethod
    def _types(cls, v: list[str]) -> list[str]:
        bad = [x for x in v if x not in ASSET_TYPES]
        if bad or not v:
            raise ValueError(f"asset_types must be from {list(ASSET_TYPES)}")
        return v

    @model_validator(mode="after")
    def _where(self):
        if bool(self.page) == bool(self.url):
            raise ValueError("a template needs exactly one of: page (symbol sub-page) or url (pattern)")
        if self.url and not self.url.startswith("https://www.barchart.com/"):
            raise ValueError("url must start with https://www.barchart.com/")
        return self

    @property
    def label(self) -> str:
        return file_label_from(self.file_label or self.name)

    def url_for(self, symbol: str, asset_path: str) -> str:
        from urllib.parse import quote
        sym = quote(symbol, safe="$*")
        if self.url:
            return self.url.replace("{symbol}", sym).replace("{asset_path}", asset_path)
        return SYMBOL_PAGE_URL.format(asset_path=asset_path, symbol=sym, page=self.page)


class TemplateSet(BaseModel):
    templates: list[Template] = []

    @model_validator(mode="after")
    def _unique(self):
        ids = [t.id for t in self.templates]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError(f"duplicate template ids: {sorted(dup)}")
        return self

    def get(self, template_id: str) -> Optional[Template]:
        return next((t for t in self.templates if t.id == template_id), None)


def load_templates(config_dir: Path = DEFAULT_CONFIG_DIR) -> TemplateSet:
    path = config_dir / "templates.yaml"
    if not path.exists():
        return TemplateSet()
    raw = _read_yaml(path) or []
    if isinstance(raw, dict) and "templates" in raw:
        raw = raw["templates"]
    try:
        return TemplateSet.model_validate({"templates": raw})
    except Exception as e:
        raise ConfigError(_format_error("templates.yaml", e))


TEMPLATES_HEADER = """# GCIP Barchart Collector - report templates (one recipe, any symbol)
#
# A template is offered for a symbol when Barchart links its `page` from the symbol's
# overview page (/{asset_path}/quotes/{symbol}/overview). Edited from the dashboard
# (Templates page) or by hand; the collector reloads this file automatically.
#
#   page:      sub-page of the symbol, e.g. gamma-exposure (or url: with {symbol}/{asset_path})
#   methods:   csv (Barchart's download), text (tables/text as JSON), png (region screenshot)
#   supports:  expiration (rolling expiry rules), moneyness (strike range)
#   schedule:  default schedule for new symbol reports (each one can be changed)
"""


def save_templates(ts: TemplateSet, config_dir: Path = DEFAULT_CONFIG_DIR) -> Path:
    TemplateSet.model_validate(ts.model_dump())
    path = config_dir / "templates.yaml"
    data = [t.model_dump(exclude_defaults=True, exclude_none=True) | {"id": t.id, "name": t.name,
            "schedule": t.schedule.model_dump(exclude_none=True, exclude_defaults=True)} for t in ts.templates]
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)
    if path.exists():
        backup_dir = config_dir / "backups"
        backup_dir.mkdir(exist_ok=True)
        shutil.copy2(path, backup_dir / f"templates_{datetime.now():%Y%m%d_%H%M%S}.yaml")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(TEMPLATES_HEADER + "\n" + body, encoding="utf-8")
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------
# Loading / saving
# --------------------------------------------------------------------------
def _read_yaml(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError(f"missing file: {path}")
    except yaml.YAMLError as e:
        raise ConfigError(f"{path.name} is not valid YAML: {e}")


def _format_error(name: str, e: Exception) -> str:
    errors = getattr(e, "errors", None)
    if callable(errors):
        lines = []
        for err in e.errors():
            loc = ".".join(str(x) for x in err["loc"])
            lines.append(f"  - {loc}: {err['msg']}")
        return f"{name} is invalid:\n" + "\n".join(lines)
    return f"{name} is invalid: {e}"


def load_settings(config_dir: Path = DEFAULT_CONFIG_DIR) -> Settings:
    raw = _read_yaml(config_dir / "settings.yaml") or {}
    try:
        return Settings.model_validate(raw)
    except Exception as e:
        raise ConfigError(_format_error("settings.yaml", e))


def load_register(config_dir: Path = DEFAULT_CONFIG_DIR) -> Register:
    raw = _read_yaml(config_dir / "reports.yaml")
    if isinstance(raw, dict) and "reports" in raw:
        raw = raw["reports"]
    if not isinstance(raw, list):
        raise ConfigError("reports.yaml must be a list of reports")
    try:
        return Register.model_validate({"reports": raw})
    except Exception as e:
        raise ConfigError(_format_error("reports.yaml", e))


EDITABLE_SETTINGS = {
    # path in settings.yaml -> (type, label)
    "data_root": (str, "Data folder"),
    "storage.onedrive_dir": (str, "OneDrive folder (copy of every file)"),
    "storage.external_dir": (str, "External folder (copy of every file)"),
    "storage.filename_pattern": (str, "File name pattern"),
    "quota.daily_cap": (int, "Daily download allowance"),
    "quota.safety_reserve": (int, "Reserve for manual downloads"),
    "quota.reset_time": (str, "Allowance reset time (Eastern)"),
    "quota.text_counts": (bool, "Text captures count as downloads"),
    "quota.screenshot_counts": (bool, "Screenshots count as downloads"),
    "browser.min_gap_seconds": (float, "Pause between downloads (seconds)"),
    "browser.page_timeout_seconds": (int, "Page load timeout (seconds)"),
    "browser.idle_close_minutes": (int, "Close the browser after this many idle minutes (0 = never)"),
    "retry.max_attempts": (int, "Attempts per download"),
    "retry.circuit_breaker_failures": (int, "Pause a report after this many failures"),
    "retry.circuit_breaker_cooldown_minutes": (int, "Pause length (minutes)"),
    "validation.min_rows": (int, "Minimum rows in a valid file"),
    "validation.on_schema_change": (str, "When columns change (alert or quarantine)"),
    "notifications.windows_toast": (bool, "Windows notifications"),
    "notifications.webhook_url": (str, "Phone push URL (for example ntfy.sh)"),
    "notifications.low_quota_warning": (int, "Warn when fewer downloads remain than"),
}


def _yaml_scalar(value) -> str:
    if value is None or value == "":
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return '"' + str(value).replace("\\", "/").replace('"', '\\"') + '"'


def update_settings_file(changes: dict, config_dir: Path = DEFAULT_CONFIG_DIR) -> Settings:
    """Change individual values in settings.yaml while keeping its comments and layout.
    `changes` maps dotted paths (see EDITABLE_SETTINGS) to new values. The result is
    validated before anything is written. Returns the new Settings."""
    path = config_dir / "settings.yaml"
    lines = path.read_text(encoding="utf-8").splitlines()
    for key, value in changes.items():
        if key not in EDITABLE_SETTINGS:
            raise ConfigError(f"{key} cannot be changed from the dashboard")
        typ = EDITABLE_SETTINGS[key][0]
        if value is not None and value != "":
            try:
                value = (value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")) \
                    if typ is bool else typ(value)
            except (TypeError, ValueError):
                raise ConfigError(f"{EDITABLE_SETTINGS[key][1]}: invalid value {value!r}")
        parts = key.split(".")
        section, name = (parts[0], parts[1]) if len(parts) == 2 else (None, parts[0])
        current, done = None, False
        for i, line in enumerate(lines):
            top = re.match(r"^([A-Za-z_]+):\s*(#.*)?$", line)
            if top:
                current = top.group(1)
                continue
            if not line.startswith(" ") and line.strip():
                current = None
            indent = "  " if section else ""
            if (section and current == section) or (not section and not line.startswith(" ")):
                m = re.match(rf"^({indent}{name}:\s*)([^#]*?)(\s*#.*)?$", line)
                if m:
                    lines[i] = f"{m.group(1)}{_yaml_scalar(value)}{(m.group(3) or '')}"
                    done = True
                    break
        if not done:
            if section:
                idx = next((i for i, l in enumerate(lines) if re.match(rf"^{section}:\s*(#.*)?$", l)), None)
                if idx is None:
                    lines += [f"{section}:", f"  {name}: {_yaml_scalar(value)}"]
                else:
                    lines.insert(idx + 1, f"  {name}: {_yaml_scalar(value)}")
            else:
                lines.insert(0, f"{name}: {_yaml_scalar(value)}")
    text = "\n".join(lines) + "\n"
    try:
        new = Settings.model_validate(yaml.safe_load(text) or {})
    except Exception as e:
        raise ConfigError(_format_error("settings", e))
    backup_dir = config_dir / "backups"
    backup_dir.mkdir(exist_ok=True)
    shutil.copy2(path, backup_dir / f"settings_{datetime.now():%Y%m%d_%H%M%S}.yaml")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return new


def set_enabled_in_file(changes: dict[str, bool], config_dir: Path = DEFAULT_CONFIG_DIR) -> Register:
    """Switch reports on or off by editing only their `enabled:` lines, so the
    register keeps its comments and layout. Returns the reloaded register."""
    path = config_dir / "reports.yaml"
    lines = path.read_text(encoding="utf-8").splitlines()
    current, seen = None, set()
    out: list[str] = []
    for line in lines:
        m = re.match(r"^- id:\s*([a-z0-9_]+)\s*$", line)
        if m:
            current = m.group(1)
            out.append(line)
            if current in changes and not any(re.match(r"^  enabled:", l) for l in _block(lines, current)):
                out.append(f"  enabled: {'true' if changes[current] else 'false'}")
                seen.add(current)
            continue
        if current in changes and re.match(r"^  enabled:\s*(true|false)\b", line):
            out.append(re.sub(r"(true|false)", "true" if changes[current] else "false", line, count=1))
            seen.add(current)
            continue
        out.append(line)
    missing = set(changes) - seen
    if missing:
        raise ConfigError(f"unknown report(s): {sorted(missing)}")
    text = "\n".join(out) + "\n"
    try:
        reg = Register.model_validate({"reports": yaml.safe_load(text)})
    except Exception as e:
        raise ConfigError(_format_error("reports.yaml", e))
    backup_dir = config_dir / "backups"
    backup_dir.mkdir(exist_ok=True)
    shutil.copy2(path, backup_dir / f"reports_{datetime.now():%Y%m%d_%H%M%S}.yaml")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return reg


REPORT_KEY_ORDER = ["id", "name", "description", "asset_class", "url", "page_type", "views", "view_labels",
                    "view_params", "view_url_param", "views_share_columns", "schedule", "priority", "enabled", "email_covered",
                    "verified", "expected_min_rows", "symbol", "file_label", "methods", "params", "capture",
                    "steps", "notes"]
_PLAIN = re.compile(r"^[A-Za-z0-9_+./-]+$")


def _flow_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_flow_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_flow_value(x)}" for k, x in v.items()) + "}"
    s = str(v)
    return s if _PLAIN.match(s) and s.lower() not in ("true", "false", "null", "yes", "no") else json.dumps(s, ensure_ascii=False)


def format_report(report: "Report") -> list[str]:
    """YAML lines for one register entry, in the register's usual compact style."""
    data = report.model_dump(exclude_defaults=True)
    data["enabled"] = report.enabled
    data["views"] = report.views
    data["priority"] = report.priority
    sched = {k: v for k, v in report.schedule.model_dump(exclude_none=True).items()
             if not (k == "manual" and v is False)}
    sched.setdefault("days", report.schedule.days)
    data["schedule"] = sched
    lines = []
    for key in REPORT_KEY_ORDER + [k for k in data if k not in REPORT_KEY_ORDER]:
        if key not in data or data[key] in ("", None, {}):
            continue
        v = data[key]
        if key in ("description", "notes"):
            val = json.dumps(v, ensure_ascii=False)
        elif key == "name":
            val = v if not re.search(r"[:#\[\]{}&*!|>'\"%@`]", v) else json.dumps(v, ensure_ascii=False)
        elif key == "url":
            val = v
        else:
            val = _flow_value(v)
        lines.append(("- " if key == "id" else "  ") + f"{key}: {val}")
    return lines


def replace_report_in_file(report: "Report", config_dir: Path = DEFAULT_CONFIG_DIR) -> Register:
    """Rewrite one report's block in reports.yaml, leaving every other line (and all
    comments) untouched. Returns the reloaded register."""
    path = config_dir / "reports.yaml"
    lines = path.read_text(encoding="utf-8").split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(rf"^- id:\s*{report.id}\s*$", l)), None)
    if start is None:
        raise ConfigError(f"report {report.id} not found in reports.yaml")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("- id:") or lines[i].startswith("#")), len(lines))
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    new_lines = lines[:start] + format_report(report) + lines[end:]
    text = "\n".join(new_lines)
    try:
        reg = Register.model_validate({"reports": yaml.safe_load(text)})
    except Exception as e:
        raise ConfigError(_format_error("reports.yaml", e))
    backup_dir = config_dir / "backups"
    backup_dir.mkdir(exist_ok=True)
    shutil.copy2(path, backup_dir / f"reports_{datetime.now():%Y%m%d_%H%M%S}.yaml")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return reg


def _write_register_text(text: str, config_dir: Path) -> Register:
    try:
        reg = Register.model_validate({"reports": yaml.safe_load(text)})
    except Exception as e:
        raise ConfigError(_format_error("reports.yaml", e))
    path = config_dir / "reports.yaml"
    backup_dir = config_dir / "backups"
    backup_dir.mkdir(exist_ok=True)
    shutil.copy2(path, backup_dir / f"reports_{datetime.now():%Y%m%d_%H%M%S}.yaml")
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return reg


def add_report_to_file(report: "Report", config_dir: Path = DEFAULT_CONFIG_DIR) -> Register:
    """Append a new report (Add New Report) to reports.yaml under a 'CUSTOM' section."""
    path = config_dir / "reports.yaml"
    text = path.read_text(encoding="utf-8").rstrip("\n")
    if any(re.match(rf"^- id:\s*{report.id}\s*$", l) for l in text.split("\n")):
        raise ConfigError(f"a report with id {report.id} already exists")
    marker = "# =================================================================== CUSTOM (added from the dashboard)"
    if marker not in text:
        text += "\n\n" + marker
    text += "\n" + "\n".join(format_report(report)) + "\n"
    return _write_register_text(text, config_dir)


def delete_report_from_file(report_id: str, config_dir: Path = DEFAULT_CONFIG_DIR) -> Register:
    path = config_dir / "reports.yaml"
    lines = path.read_text(encoding="utf-8").split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(rf"^- id:\s*{report_id}\s*$", l)), None)
    if start is None:
        raise ConfigError(f"report {report_id} not found in reports.yaml")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("- id:") or lines[i].startswith("#")),
               len(lines))
    while end < len(lines) and not lines[end].strip():
        end += 1
    return _write_register_text("\n".join(lines[:start] + lines[end:]), config_dir)


def _block(lines: list[str], report_id: str) -> list[str]:
    start = next((i for i, l in enumerate(lines) if re.match(rf"^- id:\s*{report_id}\s*$", l)), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("- id:")), len(lines))
    return lines[start:end]


def save_register(register: Register, config_dir: Path = DEFAULT_CONFIG_DIR) -> Path:
    """Write the register back (used by the dashboard). Keeps a timestamped backup."""
    path = config_dir / "reports.yaml"
    if path.exists():
        backup_dir = config_dir / "backups"
        backup_dir.mkdir(exist_ok=True)
        shutil.copy2(path, backup_dir / f"reports_{datetime.now():%Y%m%d_%H%M%S}.yaml")
    data = [r.model_dump(exclude_defaults=True, exclude_none=True) for r in register.reports]
    # keep the fields people look for first at the top of each entry
    order = ["id", "name", "asset_class", "url", "page_type", "views", "schedule", "priority",
             "enabled", "email_covered", "verified"]
    data = [{**{k: d[k] for k in order if k in d}, **{k: v for k, v in d.items() if k not in order}} for d in data]
    tmp = path.with_suffix(".yaml.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# GCIP Barchart Collector - report register\n")
        f.write("# Edited by the dashboard; previous versions are in config/backups/\n\n")
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, width=120)
    tmp.replace(path)
    return path
