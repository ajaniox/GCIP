"""Symbols, symbol reports and watchlists (scope 3, 5, 6, 7).

* A *symbol* is resolved once on Barchart (name, asset type, which sub-pages exist)
  and cached in the `symbols` table.
* A *target* is one template collected for one symbol, with optional overrides
  (schedule, views, methods, priority, params such as the expiration rule).
* A *watchlist* applies templates to all of its members.

Targets and watchlist rules are turned into ordinary `Report` objects, so the
scheduler, quota guard, worker and file pipeline treat them like any other report.
A target for the same template, symbol and params overrides the watchlist's rule.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Iterable, Optional

from .config import Report, Schedule, Template, TemplateSet
from .storage.db import Database, utcnow_iso

# --------------------------------------------------------------------------
# Symbol text
# --------------------------------------------------------------------------
SYMBOL_RE = re.compile(r"^[\^$]?[A-Za-z0-9.\-]{1,15}(\*\d)?$")


def clean_symbol(text: str) -> str:
    s = (text or "").strip().upper()
    if not SYMBOL_RE.match(s):
        raise ValueError(f"{text!r} does not look like a symbol (letters, digits, . - and an optional $ ^ prefix)")
    return s


def candidates(query: str) -> list[str]:
    """Barchart spellings to try: indices use $ (VIX -> $VIX), forex and crypto use ^."""
    s = clean_symbol(query)
    if s[0] in "$^":
        return [s]
    out = [s, "$" + s]
    if len(s) == 6 and s.isalpha():
        out.append("^" + s)        # currency pairs such as EURUSD
    if s.endswith("USD") and s.isalpha():
        out.append("^" + s)        # crypto such as BTCUSD
    return list(dict.fromkeys(out))


def symbol_slug(symbol: str) -> str:
    """Report-id form: SPY -> spy, $VIX -> idx_vix, ^EURUSD -> fx_eurusd, ES*0 -> es_0."""
    s = symbol.lower()
    prefix = "idx_" if s.startswith("$") else "fx_" if s.startswith("^") else ""
    return prefix + re.sub(r"[^a-z0-9]+", "_", s.lstrip("$^")).strip("_")


ASSET_PATH_TYPES = {"etfs-funds": "etf", "futures": "future", "forex": "forex", "crypto": "crypto",
                    "stocks": "stock", "indices": "index"}


def asset_type_of(symbol: str, asset_path: str) -> str:
    if symbol.startswith("$"):
        return "index"
    if symbol.startswith("^"):
        return "crypto" if asset_path == "crypto" else "forex"
    return ASSET_PATH_TYPES.get(asset_path, "stock")


@dataclass
class SymbolInfo:
    symbol: str
    name: str
    asset_type: str
    asset_path: str
    pages: list[str] = field(default_factory=list)
    resolved_at: str = ""

    def as_dict(self) -> dict:
        return {"symbol": self.symbol, "name": self.name, "asset_type": self.asset_type,
                "asset_path": self.asset_path, "pages": self.pages, "resolved_at": self.resolved_at}


# --------------------------------------------------------------------------
# Expiration rules (scope 5): resolved against the page's own expiration list
# --------------------------------------------------------------------------
EXP_VALUE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-([a-z]))?$")
EXPIRATION_RULES_HELP = ("nearest | weekly | monthly | 0dte | dte:1-7 | dte:7-14 | dte:<from>-<to> | "
                         "fixed:YYYY-MM-DD (add historical: 'true' to keep an expired date)")


class NoMatchingExpiration(Exception):
    """No listed expiration satisfies the rule (e.g. 0 DTE on a day without one)."""


def validate_rule(rule: str) -> str:
    r = (rule or "").strip().lower()
    if r in ("nearest", "weekly", "monthly", "0dte"):
        return r
    if re.fullmatch(r"dte:\d+-\d+", r):
        a, b = map(int, r[4:].split("-"))
        if a > b:
            raise ValueError("dte range must be <from>-<to>")
        return r
    if re.fullmatch(r"fixed:\d{4}-\d{2}-\d{2}", r):
        date.fromisoformat(r[6:])
        return r
    raise ValueError(f"unknown expiration rule {rule!r}; use {EXPIRATION_RULES_HELP}")


def pick_expiration(values: Iterable[str], rule: str, today: date, historical: bool = False) -> str:
    """Choose one of the page's expiration values (e.g. '2026-12-04-w') for a rule.
    Expired dates are never chosen unless historical collection is asked for."""
    rule = validate_rule(rule)
    parsed = []
    for v in values:
        m = EXP_VALUE_RE.match(v or "")
        if m:
            parsed.append((date.fromisoformat(m.group(1)), (m.group(2) or ""), v))
    parsed.sort()
    live = [p for p in parsed if p[0] >= today]
    if rule.startswith("fixed:"):
        want = date.fromisoformat(rule[6:])
        if want < today and not historical:
            raise NoMatchingExpiration(f"fixed expiration {want} has expired (set historical: true to keep it)")
        for d, _, v in parsed:
            if d == want:
                return v
        raise NoMatchingExpiration(f"expiration {want} is not listed on the page")
    if not live:
        raise NoMatchingExpiration("the page lists no current expirations")
    if rule == "nearest":
        return live[0][2]
    if rule == "0dte":
        for d, _, v in live:
            if d == today:
                return v
        raise NoMatchingExpiration(f"no expiration today ({today})")
    if rule in ("weekly", "monthly"):
        kind = rule[0]
        for d, k, v in live:
            if k == kind:
                return v
        raise NoMatchingExpiration(f"no {rule} expiration listed")
    a, b = map(int, rule[4:].split("-"))
    for d, _, v in live:
        if a <= (d - today).days <= b:
            return v
    raise NoMatchingExpiration(f"no expiration {a}-{b} days out")


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------
def _j(v) -> Optional[str]:
    return None if v is None else json.dumps(v, sort_keys=True)


def _params_key(params: Optional[dict]) -> str:
    return json.dumps({k: str(v) for k, v in (params or {}).items() if v not in (None, "")}, sort_keys=True)


class SymbolStore:
    def __init__(self, db: Database):
        self.db = db

    # ---- symbols ----------------------------------------------------------------
    def save_symbol(self, info: SymbolInfo) -> SymbolInfo:
        info.resolved_at = info.resolved_at or utcnow_iso()
        self.db.execute(
            "INSERT INTO symbols(symbol, name, asset_type, asset_path, pages, resolved_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, asset_type=excluded.asset_type, "
            "asset_path=excluded.asset_path, pages=excluded.pages, resolved_at=excluded.resolved_at",
            (info.symbol, info.name, info.asset_type, info.asset_path, json.dumps(info.pages), info.resolved_at))
        return info

    def symbol(self, symbol: str) -> Optional[SymbolInfo]:
        r = self.db.one("SELECT * FROM symbols WHERE symbol=?", (symbol,))
        if r is None:
            return None
        return SymbolInfo(r["symbol"], r["name"], r["asset_type"], r["asset_path"], json.loads(r["pages"] or "[]"),
                          r["resolved_at"])

    def find_cached(self, query: str) -> Optional[SymbolInfo]:
        for c in candidates(query):
            info = self.symbol(c)
            if info:
                return info
        return None

    def symbols(self) -> list[SymbolInfo]:
        return [self.symbol(r["symbol"]) for r in self.db.query("SELECT symbol FROM symbols ORDER BY symbol")]

    # ---- targets (one template for one symbol) ---------------------------------------
    def add_target(self, template_id: str, symbol: str, params: Optional[dict] = None,
                   schedule: Optional[dict] = None, views: Optional[list] = None, methods: Optional[list] = None,
                   priority: Optional[int] = None, enabled: bool = True) -> int:
        key = _params_key(params)
        self.db.execute(
            "INSERT INTO targets(template_id, symbol, params, schedule, views, methods, priority, enabled, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(template_id, symbol, params) DO UPDATE SET "
            "schedule=excluded.schedule, views=excluded.views, methods=excluded.methods, "
            "priority=excluded.priority, enabled=excluded.enabled",
            (template_id, symbol, key, _j(schedule), _j(views), _j(methods), priority, int(enabled), utcnow_iso()))
        return self.db.one("SELECT id FROM targets WHERE template_id=? AND symbol=? AND params=?",
                           (template_id, symbol, key))["id"]

    def update_target(self, target_id: int, **fields) -> None:
        allowed = {"schedule", "views", "methods", "priority", "enabled", "params"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"cannot change {k}")
            sets.append(f"{k}=?")
            vals.append(_params_key(v) if k == "params" else int(v) if k == "enabled" else
                        v if k == "priority" else _j(v))
        if sets:
            self.db.execute(f"UPDATE targets SET {', '.join(sets)} WHERE id=?", (*vals, target_id))

    def delete_target(self, target_id: int) -> None:
        self.db.execute("DELETE FROM targets WHERE id=?", (target_id,))

    def targets(self) -> list[dict]:
        return [self._target_row(r) for r in self.db.query("SELECT * FROM targets ORDER BY symbol, template_id")]

    @staticmethod
    def _target_row(r) -> dict:
        return {"id": r["id"], "template_id": r["template_id"], "symbol": r["symbol"],
                "params": json.loads(r["params"] or "{}"),
                "schedule": json.loads(r["schedule"]) if r["schedule"] else None,
                "views": json.loads(r["views"]) if r["views"] else None,
                "methods": json.loads(r["methods"]) if r["methods"] else None,
                "priority": r["priority"], "enabled": bool(r["enabled"])}

    # ---- watchlists -------------------------------------------------------------------
    def create_watchlist(self, name: str) -> int:
        name = (name or "").strip()
        if not name:
            raise ValueError("a watchlist needs a name")
        self.db.execute("INSERT INTO watchlists(name, enabled, created_at) VALUES(?,1,?)", (name, utcnow_iso()))
        return self.db.one("SELECT id FROM watchlists WHERE name=?", (name,))["id"]

    def rename_watchlist(self, wl_id: int, name: str = None, enabled: Optional[bool] = None) -> None:
        if name:
            self.db.execute("UPDATE watchlists SET name=? WHERE id=?", (name.strip(), wl_id))
        if enabled is not None:
            self.db.execute("UPDATE watchlists SET enabled=? WHERE id=?", (int(enabled), wl_id))

    def delete_watchlist(self, wl_id: int) -> None:
        for t in ("watchlist_members", "watchlist_templates"):
            self.db.execute(f"DELETE FROM {t} WHERE watchlist_id=?", (wl_id,))
        self.db.execute("DELETE FROM watchlists WHERE id=?", (wl_id,))

    def set_members(self, wl_id: int, symbols: Iterable[str], replace: bool = False) -> None:
        if replace:
            self.db.execute("DELETE FROM watchlist_members WHERE watchlist_id=?", (wl_id,))
        for s in symbols:
            self.db.execute("INSERT OR IGNORE INTO watchlist_members(watchlist_id, symbol, enabled) VALUES(?,?,1)",
                            (wl_id, s))

    def set_member_enabled(self, wl_id: int, symbol: str, enabled: bool) -> None:
        self.db.execute("UPDATE watchlist_members SET enabled=? WHERE watchlist_id=? AND symbol=?",
                        (int(enabled), wl_id, symbol))

    def remove_member(self, wl_id: int, symbol: str) -> None:
        self.db.execute("DELETE FROM watchlist_members WHERE watchlist_id=? AND symbol=?", (wl_id, symbol))

    def apply_template(self, wl_id: int, template_id: str, params: Optional[dict] = None,
                       schedule: Optional[dict] = None, priority: Optional[int] = None, enabled: bool = True) -> None:
        self.db.execute(
            "INSERT INTO watchlist_templates(watchlist_id, template_id, params, schedule, priority, enabled) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(watchlist_id, template_id, params) DO UPDATE SET "
            "schedule=excluded.schedule, priority=excluded.priority, enabled=excluded.enabled",
            (wl_id, template_id, _params_key(params), _j(schedule), priority, int(enabled)))

    def remove_template(self, wl_id: int, template_id: str, params: Optional[dict] = None) -> None:
        self.db.execute("DELETE FROM watchlist_templates WHERE watchlist_id=? AND template_id=? AND params=?",
                        (wl_id, template_id, _params_key(params)))

    def watchlists(self) -> list[dict]:
        out = []
        for w in self.db.query("SELECT * FROM watchlists ORDER BY name"):
            members = [{"symbol": m["symbol"], "enabled": bool(m["enabled"])} for m in
                       self.db.query("SELECT * FROM watchlist_members WHERE watchlist_id=? ORDER BY symbol", (w["id"],))]
            rules = [{"template_id": t["template_id"], "params": json.loads(t["params"] or "{}"),
                      "schedule": json.loads(t["schedule"]) if t["schedule"] else None,
                      "priority": t["priority"], "enabled": bool(t["enabled"])} for t in
                     self.db.query("SELECT * FROM watchlist_templates WHERE watchlist_id=? ORDER BY template_id", (w["id"],))]
            out.append({"id": w["id"], "name": w["name"], "enabled": bool(w["enabled"]), "members": members,
                        "templates": rules})
        return out


# --------------------------------------------------------------------------
# Targets -> Reports
# --------------------------------------------------------------------------
def report_id_for(template_id: str, symbol: str, params: dict, template: Optional[Template] = None) -> str:
    rid = f"{template_id}__{symbol_slug(symbol)}"
    differs = {k: v for k, v in params.items() if template is None or template.params.get(k) != v}
    if differs:
        rid += "__" + hashlib.sha1(_params_key(differs).encode()).hexdigest()[:6]
    return rid


def make_symbol_report(t: Template, info: SymbolInfo, params: Optional[dict] = None,
                       schedule: Optional[dict] = None, views: Optional[list] = None,
                       methods: Optional[list] = None, priority: Optional[int] = None,
                       enabled: bool = True, origin: str = "") -> Report:
    p = {**t.params, **{k: str(v) for k, v in (params or {}).items() if v not in (None, "")}}
    if "expiration" in p:
        validate_rule(p["expiration"])
    extra = ", ".join(f"{k} {v}" for k, v in p.items() if k in ("expiration", "moneyness"))
    return Report(
        id=report_id_for(t.id, info.symbol, p, t),
        name=f"{info.symbol.lstrip('$^')} {t.name}" + (f" ({extra})" if extra and p != t.params else ""),
        description=t.description, asset_class="symbols", url=t.url_for(info.symbol, info.asset_path),
        page_type=t.page_type, views=views or t.views, view_labels=t.view_labels, view_params=t.view_params,
        view_url_param=False,
        schedule=Schedule.model_validate(schedule) if schedule else t.schedule,
        priority=priority or t.priority, enabled=enabled, verified=t.verified,
        symbol=info.symbol, file_label=t.label, methods=methods or t.methods, params=p,
        steps=t.steps, capture=t.capture, template=t.id, source="symbol",
        notes=origin, views_share_columns=True)


def template_available(t: Template, info: SymbolInfo) -> bool:
    """A template applies to a symbol if its asset type fits and Barchart has the page."""
    return info.asset_type in t.asset_types and (not t.page or t.page in info.pages)


def build_symbol_reports(templates: TemplateSet, store: SymbolStore) -> tuple[list[Report], list[str]]:
    """All symbol reports from standalone targets and watchlists. Returns (reports, problems)."""
    reports: dict[str, Report] = {}
    problems: list[str] = []

    def add(t_id, symbol, origin, **kw):
        t = templates.get(t_id)
        info = store.symbol(symbol)
        if t is None:
            problems.append(f"{origin}: template {t_id!r} no longer exists")
            return
        if info is None:
            problems.append(f"{origin}: symbol {symbol} has not been looked up")
            return
        if not template_available(t, info):
            if origin.startswith("target"):
                problems.append(f"{origin}: {t.name} is not available for {symbol}")
            return      # watchlist members without this page are simply not collected
        try:
            r = make_symbol_report(t, info, origin=origin, **kw)
        except Exception as e:
            problems.append(f"{origin}: {e}")
            return
        reports[r.id] = r   # targets are added last, so they override a watchlist's rule

    for wl in store.watchlists():
        for rule in wl["templates"]:
            for m in wl["members"]:
                on = wl["enabled"] and rule["enabled"] and m["enabled"]
                add(rule["template_id"], m["symbol"], f"watchlist {wl['name']}", params=rule["params"],
                    schedule=rule["schedule"], priority=rule["priority"], enabled=on)
    for tg in store.targets():
        add(tg["template_id"], tg["symbol"], f"target {tg['id']}", params=tg["params"], schedule=tg["schedule"],
            views=tg["views"], methods=tg["methods"], priority=tg["priority"], enabled=tg["enabled"])
    return list(reports.values()), problems
