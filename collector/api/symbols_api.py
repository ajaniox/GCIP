"""API for symbol search, symbol reports, watchlists, templates and Add New Report
(scope 3, 6, 7, 8, 10). Everything that touches Barchart runs on the worker's
browser thread through Service.run_in_browser; looking things up uses no downloads.
"""
from __future__ import annotations

import base64
import csv
import io
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Optional

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from ..config import ConfigError, Register, Report, Template, TemplateSet
from ..scheduler import collection_cost, plan_day
from ..symbols import (EXPIRATION_RULES_HELP, SymbolInfo, candidates, clean_symbol, make_symbol_report,
                       validate_rule)

if TYPE_CHECKING:
    from ..service import Service

SYMBOL_CACHE_DAYS = 7


# --------------------------------------------------------------------------- bodies
class TargetRequest(BaseModel):
    templates: list[str]
    params: dict[str, str] = {}
    schedule: Optional[dict[str, Any]] = None     # None = each template's default
    priority: Optional[int] = None
    enabled: bool = True
    dry_run: bool = False


class DownloadNowRequest(BaseModel):
    templates: list[str]
    params: dict[str, str] = {}


class TargetPatch(BaseModel):
    schedule: Optional[dict[str, Any]] = None
    priority: Optional[int] = None
    enabled: Optional[bool] = None
    views: Optional[list[str]] = None
    methods: Optional[list[str]] = None
    params: Optional[dict[str, str]] = None


class WatchlistCreate(BaseModel):
    name: str


class WatchlistPatch(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None


class MembersRequest(BaseModel):
    text: str                                      # pasted symbols or CSV content
    replace: bool = False


class MemberPatch(BaseModel):
    enabled: bool


class WatchlistTemplate(BaseModel):
    template_id: str
    params: dict[str, str] = {}
    schedule: Optional[dict[str, Any]] = None
    priority: Optional[int] = None
    enabled: bool = True
    dry_run: bool = False


class TemplateBody(BaseModel):
    template: dict[str, Any]
    original_id: Optional[str] = None             # set when renaming / editing


class ReportBody(BaseModel):
    report: dict[str, Any]
    dry_run: bool = False


class ImportBody(BaseModel):
    text: str                                      # YAML: one report or a list
    dry_run: bool = False


class PreviewBody(BaseModel):
    url: str
    steps: list[dict[str, Any]] = []
    symbol: Optional[str] = None
    screenshot_selector: Optional[str] = None


# --------------------------------------------------------------------------- helpers
def parse_symbols(text: str) -> list[str]:
    """Symbols from pasted text or a CSV file: separated by commas, spaces, semicolons or
    lines; in a CSV with a header, the column named symbol/ticker is used."""
    text = (text or "").strip()
    if not text:
        return []
    first = text.splitlines()[0]
    if "," in first and re.search(r"(?i)\b(symbol|ticker)\b", first):
        rows = list(csv.DictReader(io.StringIO(text)))
        col = next((c for c in rows[0].keys() if c and re.fullmatch(r"(?i)\s*(symbol|ticker)s?\s*", c)), None) if rows else None
        items = [r.get(col, "") for r in rows] if col else []
    else:
        items = re.split(r"[\s,;|]+", text)
    out = []
    for s in items:
        s = (s or "").strip().strip('"').upper()
        if s and s not in out and not re.fullmatch(r"(?i)symbol|ticker", s):
            out.append(s)
    return out


def _quota_view(svc, before: list[Report], after: list[Report]) -> dict:
    d = datetime.now(svc.calendar.tz).date()
    day = d if svc.calendar.is_trading_day(d) else svc.calendar.next_trading_day(d)
    b = sum(r["downloads"] for r in plan_day(before, day, svc.calendar))
    a = sum(r["downloads"] for r in plan_day(after, day, svc.calendar))
    q = svc.settings.quota
    limit = q.daily_cap - q.safety_reserve
    return {"preview_day": day.isoformat(), "planned_before": b, "planned_after": a, "added": a - b,
            "limit": limit, "cap": q.daily_cap, "safety_reserve": q.safety_reserve, "fits": a <= limit,
            "left_after": limit - a}


def register_routes(app: FastAPI, svc: "Service") -> None:

    def lookup(query: str, refresh: bool = False) -> Optional[SymbolInfo]:
        try:
            clean_symbol(query)
        except ValueError as e:
            raise HTTPException(422, str(e))
        cached = svc.symbols.find_cached(query)
        if cached and not refresh:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(cached.resolved_at)
            if age < timedelta(days=SYMBOL_CACHE_DAYS):
                return cached
        from ..browser.symbol_lookup import lookup as browser_lookup
        try:
            info = svc.run_in_browser(lambda page: browser_lookup(page, query), timeout=240)
        except Exception as e:
            if cached:
                return cached
            raise HTTPException(503, f"could not look up {query} on Barchart: {e}")
        if info is None:
            return None
        return svc.symbols.save_symbol(info)

    def template_status(t: Template, info: SymbolInfo) -> dict:
        reg = svc.register
        if info.asset_type not in t.asset_types:
            available, why = False, f"not offered for {info.asset_type} symbols"
        elif t.page and t.page not in info.pages:
            available, why = False, f"Barchart has no '{t.page}' page for {info.symbol} (or not in this subscription)"
        else:
            available, why = True, ""
        r = make_symbol_report(t, info) if available else None
        existing = reg.get(r.id) if r else None
        slots = plan_day([r.model_copy(update={"enabled": True})], datetime.now(svc.calendar.tz).date(),
                         svc.calendar)[0] if r else None
        return {"id": t.id, "name": t.name, "category": t.category, "description": t.description,
                "available": available, "reason": why, "methods": t.methods, "supports": t.supports,
                "params": t.params, "schedule": t.schedule.model_dump(exclude_none=True),
                "schedule_text": t.schedule.describe(), "verified": t.verified,
                "downloads_per_day": (slots["slots"] * len(r.views) * collection_cost(r)) if r else 0,
                "report_id": existing.id if existing else None,
                "enabled": bool(existing and existing.enabled)}

    def symbol_reports(info: SymbolInfo, req_templates: list[str], params: dict, schedule, priority, enabled):
        out = []
        for tid in req_templates:
            t = svc.templates.get(tid)
            if t is None:
                raise HTTPException(404, f"unknown template {tid}")
            st = template_status(t, info)
            if not st["available"]:
                raise HTTPException(422, f"{t.name} is not available for {info.symbol}: {st['reason']}")
            p = {k: v for k, v in params.items() if v not in (None, "") and
                 (k not in ("expiration", "moneyness") or k in t.supports)}
            if "expiration" in p:
                try:
                    validate_rule(p["expiration"])
                except ValueError as e:
                    raise HTTPException(422, str(e))
            try:
                out.append((t, p, make_symbol_report(t, info, params=p, schedule=schedule, priority=priority,
                                                     enabled=enabled)))
            except Exception as e:
                raise HTTPException(422, f"{t.name}: {e}")
        return out

    # ---------------------------------------------------------------- symbols
    @app.get("/api/symbols/search")
    def symbol_search(q: str, refresh: bool = False):
        info = lookup(q, refresh)
        if info is None:
            return {"found": False, "query": q, "tried": candidates(q),
                    "message": f"Barchart does not know {q.upper()} (tried {', '.join(candidates(q))})."}
        templates = [template_status(t, info) for t in svc.templates.templates]
        known = {t.page for t in svc.templates.templates if t.page}
        return {"found": True, "symbol": info.as_dict(), "templates": templates,
                "other_pages": [p for p in info.pages if p not in known],
                "expiration_rules": EXPIRATION_RULES_HELP}

    @app.get("/api/symbols")
    def symbols_list():
        return [s.as_dict() for s in svc.symbols.symbols()]

    @app.post("/api/symbols/{symbol}/schedule")
    def schedule_selected(symbol: str, req: TargetRequest):
        info = svc.symbols.find_cached(symbol) or lookup(symbol)
        if info is None:
            raise HTTPException(404, f"unknown symbol {symbol}")
        items = symbol_reports(info, req.templates, req.params, req.schedule, req.priority, req.enabled)
        before = list(svc.register.reports)
        new_ids = {r.id for _, _, r in items}
        after = [r for r in before if r.id not in new_ids] + [r for _, _, r in items]
        result = _quota_view(svc, before, after)
        result["reports"] = [{"id": r.id, "name": r.name, "schedule": r.schedule.describe()} for _, _, r in items]
        if not req.dry_run:
            for t, p, r in items:
                svc.symbols.add_target(t.id, info.symbol, params={k: v for k, v in p.items() if t.params.get(k) != v},
                                       schedule=req.schedule, priority=req.priority, enabled=req.enabled)
            svc.rebuild_register()
            svc.notifier.event("info", "symbols", f"{info.symbol}: scheduled {', '.join(req.templates)}")
        result["saved"] = not req.dry_run
        return result

    @app.post("/api/symbols/{symbol}/download")
    def download_selected(symbol: str, req: DownloadNowRequest):
        info = svc.symbols.find_cached(symbol) or lookup(symbol)
        if info is None:
            raise HTTPException(404, f"unknown symbol {symbol}")
        items = symbol_reports(info, req.templates, req.params, None, None, False)
        jobs = []
        for t, p, r in items:
            if svc.register.get(r.id) is None:
                # Not scheduled yet: keep it as a switched-off symbol report so it can be scheduled later.
                svc.symbols.add_target(t.id, info.symbol, params={k: v for k, v in p.items() if t.params.get(k) != v},
                                       enabled=False)
        svc.rebuild_register()
        for _, _, r in items:
            for v in r.views:
                jobs.append(svc.enqueue_manual(r.id, v))
        cost = sum(collection_cost(r) * len(r.views) for _, _, r in items)
        return {"job_ids": jobs, "downloads": cost, "reports": [r.id for _, _, r in items]}

    # ---------------------------------------------------------------- targets
    @app.get("/api/targets")
    def targets_list():
        reg = svc.register
        out = []
        for tg in svc.symbols.targets():
            t = svc.templates.get(tg["template_id"])
            info = svc.symbols.symbol(tg["symbol"])
            rid = None
            if t and info:
                try:
                    rid = make_symbol_report(t, info, params=tg["params"]).id
                except Exception:
                    pass
            r = reg.get(rid) if rid else None
            out.append({**tg, "report_id": rid, "name": r.name if r else f"{tg['symbol']} {tg['template_id']}",
                        "schedule_text": r.schedule.describe() if r else None})
        return out

    @app.patch("/api/targets/{target_id}")
    def target_patch(target_id: int, req: TargetPatch):
        fields = {k: v for k, v in req.model_dump().items() if v is not None}
        if "params" in fields and fields["params"].get("expiration"):
            try:
                validate_rule(fields["params"]["expiration"])
            except ValueError as e:
                raise HTTPException(422, str(e))
        svc.symbols.update_target(target_id, **fields)
        svc.rebuild_register()
        return {"ok": True}

    @app.delete("/api/symbol-reports/{report_id}")
    def symbol_report_delete(report_id: str):
        """Remove one symbol report. One that comes from a watchlist is removed there
        (switch the member off, or remove the template)."""
        r = svc.register.get(report_id)
        if r is None or r.source != "symbol":
            raise HTTPException(404, f"{report_id} is not a symbol report")
        removed = 0
        for tg in svc.symbols.targets():
            t = svc.templates.get(tg["template_id"])
            info = svc.symbols.symbol(tg["symbol"])
            if t and info and make_symbol_report(t, info, params=tg["params"]).id == report_id:
                svc.symbols.delete_target(tg["id"])
                removed += 1
        svc.rebuild_register()
        if svc.register.get(report_id) is not None:
            raise HTTPException(422, f"{r.name} comes from {r.notes or 'a watchlist'}; switch the symbol off or remove "
                                     f"the template on the Watchlists page")
        svc.jobs.skip_pending_for_report(report_id, "symbol report removed")
        return {"ok": True, "removed": removed}

    @app.delete("/api/targets/{target_id}")
    def target_delete(target_id: int):
        svc.symbols.delete_target(target_id)
        svc.rebuild_register()
        return {"ok": True}

    # ---------------------------------------------------------------- watchlists
    @app.get("/api/watchlists")
    def watchlists_list():
        reg = svc.register
        out = []
        for wl in svc.symbols.watchlists():
            reports = [r for r in reg.reports if r.notes == f"watchlist {wl['name']}"]
            d = datetime.now(svc.calendar.tz).date()
            day = d if svc.calendar.is_trading_day(d) else svc.calendar.next_trading_day(d)
            wl["downloads_per_day"] = sum(x["downloads"] for x in plan_day(reports, day, svc.calendar))
            wl["report_count"] = len(reports)
            for m in wl["members"]:
                info = svc.symbols.symbol(m["symbol"])
                m["name"] = info.name if info else None
            out.append(wl)
        return out

    @app.post("/api/watchlists")
    def watchlist_create(req: WatchlistCreate):
        try:
            return {"id": svc.symbols.create_watchlist(req.name)}
        except Exception as e:
            raise HTTPException(422, f"could not create watchlist: {e}")

    @app.patch("/api/watchlists/{wl_id}")
    def watchlist_patch(wl_id: int, req: WatchlistPatch):
        svc.symbols.rename_watchlist(wl_id, req.name, req.enabled)
        svc.rebuild_register()
        return {"ok": True}

    @app.delete("/api/watchlists/{wl_id}")
    def watchlist_delete(wl_id: int):
        svc.symbols.delete_watchlist(wl_id)
        svc.rebuild_register()
        return {"ok": True}

    @app.post("/api/watchlists/{wl_id}/members")
    def watchlist_members(wl_id: int, req: MembersRequest):
        wanted = parse_symbols(req.text)
        if not wanted:
            raise HTTPException(422, "no symbols found in the text")
        added, unknown = [], []
        for s in wanted:
            try:
                info = lookup(s)
            except HTTPException as e:
                unknown.append(f"{s} ({e.detail})")
                continue
            if info is None:
                unknown.append(s)
            else:
                added.append(info.symbol)
        svc.symbols.set_members(wl_id, added, replace=req.replace)
        svc.rebuild_register()
        return {"added": added, "unknown": unknown}

    @app.patch("/api/watchlists/{wl_id}/members/{symbol}")
    def watchlist_member_patch(wl_id: int, symbol: str, req: MemberPatch):
        svc.symbols.set_member_enabled(wl_id, symbol, req.enabled)
        svc.rebuild_register()
        return {"ok": True}

    @app.delete("/api/watchlists/{wl_id}/members/{symbol}")
    def watchlist_member_delete(wl_id: int, symbol: str):
        svc.symbols.remove_member(wl_id, symbol)
        svc.rebuild_register()
        return {"ok": True}

    @app.post("/api/watchlists/{wl_id}/templates")
    def watchlist_apply(wl_id: int, req: WatchlistTemplate):
        t = svc.templates.get(req.template_id)
        if t is None:
            raise HTTPException(404, f"unknown template {req.template_id}")
        wl = next((w for w in svc.symbols.watchlists() if w["id"] == wl_id), None)
        if wl is None:
            raise HTTPException(404, "unknown watchlist")
        params = {k: v for k, v in req.params.items() if v not in (None, "")}
        if params.get("expiration"):
            try:
                validate_rule(params["expiration"])
            except ValueError as e:
                raise HTTPException(422, str(e))
        before = list(svc.register.reports)
        new = []
        skipped = []
        for m in wl["members"]:
            info = svc.symbols.symbol(m["symbol"])
            if info is None or info.asset_type not in t.asset_types or (t.page and t.page not in info.pages):
                skipped.append(m["symbol"])
                continue
            new.append(make_symbol_report(t, info, params=params, schedule=req.schedule, priority=req.priority,
                                          enabled=req.enabled and m["enabled"] and wl["enabled"],
                                          origin=f"watchlist {wl['name']}"))
        ids = {r.id for r in new}
        result = _quota_view(svc, before, [r for r in before if r.id not in ids] + new)
        result["skipped"] = skipped
        if not req.dry_run:
            svc.symbols.apply_template(wl_id, t.id, params, req.schedule, req.priority, req.enabled)
            svc.rebuild_register()
        result["saved"] = not req.dry_run
        return result

    @app.delete("/api/watchlists/{wl_id}/templates/{template_id}")
    def watchlist_unapply(wl_id: int, template_id: str, params: str = "{}"):
        import json
        svc.symbols.remove_template(wl_id, template_id, json.loads(params or "{}"))
        svc.rebuild_register()
        return {"ok": True}

    @app.post("/api/watchlists/{wl_id}/download")
    def watchlist_download(wl_id: int, template_id: Optional[str] = None):
        wl = next((w for w in svc.symbols.watchlists() if w["id"] == wl_id), None)
        if wl is None:
            raise HTTPException(404, "unknown watchlist")
        reports = [r for r in svc.register.reports if r.notes == f"watchlist {wl['name']}"
                   and (template_id is None or r.template == template_id)]
        members_on = {m["symbol"] for m in wl["members"] if m["enabled"]}
        jobs = [svc.enqueue_manual(r.id, v) for r in reports if r.symbol in members_on for v in r.views]
        return {"job_ids": jobs, "downloads": sum(collection_cost(r) * len(r.views) for r in reports
                                                   if r.symbol in members_on)}

    @app.get("/api/watchlists/{wl_id}/export.csv", response_class=PlainTextResponse)
    def watchlist_export(wl_id: int):
        wl = next((w for w in svc.symbols.watchlists() if w["id"] == wl_id), None)
        if wl is None:
            raise HTTPException(404, "unknown watchlist")
        lines = ["symbol,name,enabled"]
        for m in wl["members"]:
            info = svc.symbols.symbol(m["symbol"])
            name = (info.name if info else "").replace('"', "'")
            lines.append(f'{m["symbol"]},"{name}",{str(m["enabled"]).lower()}')
        return "\n".join(lines) + "\n"

    # ---------------------------------------------------------------- templates
    @app.get("/api/templates")
    def templates_list():
        return [t.model_dump() | {"schedule_text": t.schedule.describe()} for t in svc.templates.templates]

    @app.post("/api/templates")
    def template_save(req: TemplateBody):
        try:
            t = Template.model_validate(req.template)
        except Exception as e:
            raise HTTPException(422, str(e))
        items = [x for x in svc.templates.templates if x.id not in (t.id, req.original_id)]
        if req.original_id is None and svc.templates.get(t.id):
            raise HTTPException(422, f"a template with id {t.id} already exists")
        items.append(t)
        try:
            svc.save_templates(TemplateSet(templates=items))
        except Exception as e:
            raise HTTPException(422, str(e))
        return {"ok": True, "id": t.id}

    @app.delete("/api/templates/{template_id}")
    def template_delete(template_id: str):
        used = [tg for tg in svc.symbols.targets() if tg["template_id"] == template_id]
        used_wl = [w["name"] for w in svc.symbols.watchlists() if any(r["template_id"] == template_id for r in w["templates"])]
        if used or used_wl:
            raise HTTPException(422, f"template is in use by {len(used)} symbol report(s) and watchlists {used_wl}; "
                                     f"remove those first")
        svc.save_templates(TemplateSet(templates=[t for t in svc.templates.templates if t.id != template_id]))
        return {"ok": True}

    # ---------------------------------------------------------------- Add New Report
    def _report_from(body: dict, existing_id: Optional[str] = None) -> Report:
        data = dict(body)
        if not data.get("id"):
            base = re.sub(r"[^a-z0-9]+", "_", (data.get("name") or "").lower()).strip("_")[:40] or "custom_report"
            rid, n = base, 2
            while svc.register.get(rid) is not None and rid != existing_id:
                rid, n = f"{base}_{n}", n + 1
            data["id"] = rid
        data.setdefault("asset_class", "custom")
        data.setdefault("schedule", {"manual": True})
        data.setdefault("page_type", "steps")
        if data.get("page_type") == "steps":
            data.setdefault("view_url_param", False)
        data.pop("source", None)
        try:
            return Report.model_validate(data)
        except Exception as e:
            raise HTTPException(422, str(e))

    @app.post("/api/reports")
    def report_create(req: ReportBody):
        r = _report_from(req.report)
        if svc.register.get(r.id) is not None:
            raise HTTPException(422, f"a report with id {r.id} already exists")
        before = list(svc.register.reports)
        result = _quota_view(svc, before, before + [r])
        result["report"] = r.model_dump(exclude_defaults=True)
        if not req.dry_run:
            try:
                svc.add_report(r)
            except ConfigError as e:
                raise HTTPException(422, str(e))
        result["saved"] = not req.dry_run
        result["id"] = r.id
        return result

    @app.put("/api/reports/{report_id}")
    def report_replace(report_id: str, req: ReportBody):
        current = svc.register.get(report_id)
        if current is None:
            raise HTTPException(404, f"unknown report {report_id}")
        if current.source == "symbol":
            raise HTTPException(422, "symbol reports are changed from their template or with PATCH")
        r = _report_from({**req.report, "id": report_id}, existing_id=report_id)
        before = list(svc.register.reports)
        result = _quota_view(svc, before, [r if x.id == report_id else x for x in before])
        if not req.dry_run:
            try:
                svc.update_report(r)
            except ConfigError as e:
                raise HTTPException(422, str(e))
        result["saved"] = not req.dry_run
        return result

    @app.post("/api/reports/{report_id}/duplicate")
    def report_duplicate(report_id: str):
        current = svc.register.get(report_id)
        if current is None or current.source == "symbol":
            raise HTTPException(404, f"unknown report {report_id}")
        data = current.model_dump(exclude_defaults=True)
        data.pop("id")
        data["name"] = current.name + " (copy)"
        data["enabled"] = False
        data["verified"] = False
        r = _report_from(data)
        svc.add_report(r)
        return {"id": r.id}

    @app.delete("/api/reports/{report_id}")
    def report_delete(report_id: str):
        try:
            svc.delete_report(report_id)
        except ConfigError as e:
            raise HTTPException(422, str(e))
        return {"ok": True}

    @app.get("/api/reports/{report_id}/export", response_class=PlainTextResponse)
    def report_export(report_id: str):
        from ..config import format_report
        r = svc.register.get(report_id)
        if r is None:
            raise HTTPException(404, f"unknown report {report_id}")
        return "\n".join(format_report(r.model_copy(update={"source": "register", "notes": r.notes}))) + "\n"

    @app.get("/api/reports-export", response_class=PlainTextResponse)
    def reports_export_all(custom_only: bool = True):
        from ..config import format_report
        reports = [r for r in svc.register.reports if r.source == "register" and (not custom_only or r.asset_class == "custom")]
        return "\n\n".join("\n".join(format_report(r)) for r in reports) + "\n"

    @app.post("/api/reports/import")
    def reports_import(req: ImportBody):
        try:
            raw = yaml.safe_load(req.text)
        except yaml.YAMLError as e:
            raise HTTPException(422, f"not valid YAML: {e}")
        items = raw if isinstance(raw, list) else [raw]
        reports = []
        for it in items:
            if not isinstance(it, dict):
                raise HTTPException(422, "each report must be a mapping of fields")
            # Imported reports start switched off, so nothing is downloaded before they are reviewed.
            r = _report_from({**it, "enabled": False})
            if svc.register.get(r.id) is not None:
                raise HTTPException(422, f"a report with id {r.id} already exists")
            reports.append(r)
        before = list(svc.register.reports)
        result = _quota_view(svc, before, before + reports)
        if not req.dry_run:
            for r in reports:
                svc.add_report(r)
        result["imported"] = [r.id for r in reports]
        result["saved"] = not req.dry_run
        return result

    @app.post("/api/reports/{report_id}/test")
    def report_test(report_id: str, view: Optional[str] = None):
        r = svc.register.get(report_id)
        if r is None:
            raise HTTPException(404, f"unknown report {report_id}")
        v = view or r.views[0]
        return {"job_id": svc.enqueue_manual(report_id, v), "downloads": collection_cost(r)}

    @app.post("/api/preview")
    def preview(req: PreviewBody):
        """Open a page, run steps and return a screenshot plus the controls found.
        Uses no downloads: nothing is clicked unless a step says so."""
        from ..browser.adapters.base import CAPTURE_JS, PageAdapter
        try:
            r = Report(id="preview", name="Preview", asset_class="custom", url=req.url, page_type="steps",
                       view_url_param=False, schedule={"manual": True}, steps=req.steps, symbol=req.symbol,
                       capture={"screenshot_selector": req.screenshot_selector})
        except Exception as e:
            raise HTTPException(422, str(e))

        def run(page):
            a = PageAdapter(page, r, svc.settings.browser)
            a.open("main")
            controls = page.evaluate(r"""() => {
              const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
              const sel = e => e.id ? '#' + e.id : (e.name ? `${e.tagName.toLowerCase()}[name="${e.name}"]` : null);
              return {
                selects: [...document.querySelectorAll('select')].filter(vis).map(s => ({selector: sel(s),
                    options: [...s.options].slice(0, 25).map(o => ({value: o.value, label: o.text.trim()}))})),
                inputs: [...document.querySelectorAll('input[type=text], input:not([type]), input[type=search]')].filter(vis)
                    .slice(0, 15).map(i => ({selector: sel(i), placeholder: i.placeholder})),
                download: !!document.querySelector('[data-bc-download-button], a.toolbar-button.download, a[class*=download]'),
                tables: document.querySelectorAll('table').length, grids: document.querySelectorAll('bc-data-grid').length,
                expiration: !!document.querySelector('select option[value$="-w"], select option[value$="-m"]'),
              }; }""")
            text = page.evaluate(CAPTURE_JS, [[], []])
            png, region = a.capture_png() if req.screenshot_selector else (page.screenshot(full_page=False), "viewport")
            return {"url": page.url, "title": page.title(), "controls": controls,
                    "sections": [{"heading": s.get("heading"), "type": s["type"],
                                  "columns": s.get("columns"), "rows": (s.get("rows") or [])[:5],
                                  "row_count": len(s.get("rows") or [])} for s in text["sections"]][:12],
                    "screenshot": base64.b64encode(png).decode(), "region": region}
        try:
            return svc.run_in_browser(run, timeout=240)
        except Exception as e:
            raise HTTPException(502, f"preview failed: {type(e).__name__}: {e}")
