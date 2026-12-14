"""Local API and dashboard (127.0.0.1 only)."""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from ..config import EDITABLE_SETTINGS, ConfigError, Register, Report, update_settings_file
from ..scheduler import next_slot, plan_day

if TYPE_CHECKING:
    from ..service import Service

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
CONTROL_HEADER = "x-collector"


class DownloadRequest(BaseModel):
    report_id: str
    view: str


class BulkEnable(BaseModel):
    ids: list[str]
    enabled: bool
    dry_run: bool = False


class SettingsChange(BaseModel):
    changes: dict[str, Any]


class ReportPatch(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    notes: Optional[str] = None
    enabled: Optional[bool] = None
    email_covered: Optional[bool] = None
    priority: Optional[int] = None
    views: Optional[list[str]] = None
    schedule: Optional[dict[str, Any]] = None
    dry_run: bool = False


def _row(r) -> dict:
    return {k: r[k] for k in r.keys()} if r is not None else None


_PROC_CACHE: dict = {}


def resource_usage() -> Optional[dict]:
    """CPU and memory of the collector and its browser (child processes), plus the
    whole machine. CPU figures are averages since the previous call."""
    try:
        import os
        import psutil
    except ImportError:
        return None
    try:
        me = psutil.Process(os.getpid())
        procs = [me] + me.children(recursive=True)
        cpu = rss = 0.0
        alive = set()
        for p in procs:
            try:
                cached = _PROC_CACHE.setdefault(p.pid, p)   # reuse objects so cpu_percent has a baseline
                cpu += cached.cpu_percent(None)
                rss += cached.memory_info().rss
                alive.add(p.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        for pid in list(_PROC_CACHE):
            if pid not in alive:
                _PROC_CACHE.pop(pid, None)
        vm = psutil.virtual_memory()
        return {
            "collector_cpu_percent": round(cpu / (psutil.cpu_count() or 1), 1),
            "collector_memory_mb": round(rss / 1048576),
            "processes": len(alive),
            "system_cpu_percent": psutil.cpu_percent(None),
            "system_memory_percent": vm.percent,
            "system_memory_total_gb": round(vm.total / 1073741824, 1),
        }
    except Exception:
        return None


def create_app(svc: "Service") -> FastAPI:
    app = FastAPI(title="GCIP Barchart Collector", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def require_header_for_writes(request: Request, call_next):
        # Browsers cannot add custom headers to cross-site requests without a CORS
        # preflight (which this server never approves), so this blocks other websites
        # from triggering controls on 127.0.0.1.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CONTROL_HEADER) != "1":
            return JSONResponse({"detail": "missing X-Collector header"}, status_code=403)
        return await call_next(request)

    from .symbols_api import register_routes
    register_routes(app, svc)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/pages.js")
    def pages_js():
        return FileResponse(STATIC / "pages.js", media_type="application/javascript")

    @app.get("/api/status")
    def status():
        now = datetime.now(svc.calendar.tz)
        q = svc.quota.status(now)
        since = datetime.combine(date.fromisoformat(q.quota_day), datetime.min.time(), svc.calendar.tz)
        counts = svc.jobs.counts_since(since.astimezone(timezone.utc).isoformat(timespec="seconds"))
        upcoming = []
        for r in svc.register.reports:
            if not r.active:
                continue
            s = next_slot(r, now, svc.calendar)
            if s:
                upcoming.append({"time": s.isoformat(), "report_id": r.id, "name": r.name, "views": len(r.views)})
        upcoming.sort(key=lambda x: x["time"])
        plan = plan_day(svc.register.reports, now.date(), svc.calendar)
        pending = svc.db.one("SELECT COUNT(*) n FROM jobs WHERE state='PENDING'")["n"]
        return {
            "status": svc.status(),
            "paused_reason": svc.db.get_state("paused_reason"),
            "attention": svc.db.get_state("attention"),
            "current_job": svc.db.get_state("current_job"),
            "heartbeat": svc.db.get_state("heartbeat"),
            "now": now.isoformat(timespec="seconds"),
            "trading_day": svc.calendar.is_trading_day(now.date()),
            "quota": q.as_dict(),
            "planned_today": sum(p["downloads"] for p in plan),
            "counts_today": counts,
            "pending": pending,
            "next": upcoming[:8],
            "data_root": str(svc.settings.data_root_path),
            "site_limit_reached": svc.site_limit_reached(),
            "broken_reports": svc.broken_reports(),
            "resources": resource_usage(),
            "copy_pending": svc.db.one("SELECT COUNT(*) n FROM copy_pending")["n"],
            "copy_dirs": [str(d) for d in svc.files.copy_dirs],
        }

    @app.get("/api/jobs")
    def jobs(limit: int = 60, state: Optional[str] = None):
        states = tuple(state.upper().split(",")) if state else None
        return [_row(r) for r in svc.jobs.recent(min(limit, 500), states)]

    @app.get("/api/events")
    def events(limit: int = 100, level: Optional[str] = None):
        if level:
            rows = svc.db.query("SELECT * FROM events WHERE level=? ORDER BY id DESC LIMIT ?", (level, min(limit, 1000)))
        else:
            rows = svc.db.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", (min(limit, 1000),))
        return [_row(r) for r in rows]

    @app.get("/api/files")
    def files(limit: int = 50, report_id: Optional[str] = None):
        if report_id:
            rows = svc.db.query("SELECT * FROM catalog WHERE report_id=? ORDER BY id DESC LIMIT ?", (report_id, min(limit, 1000)))
        else:
            rows = svc.db.query("SELECT * FROM catalog ORDER BY id DESC LIMIT ?", (min(limit, 1000),))
        return [_row(r) for r in rows]

    def _report_info(r: Report, now: datetime) -> dict:
        health = svc.db.one("SELECT * FROM report_health WHERE report_id=?", (r.id,))
        last = svc.db.one("SELECT downloaded_at FROM catalog WHERE report_id=? ORDER BY id DESC LIMIT 1", (r.id,))
        s = next_slot(r, now, svc.calendar) if r.active else None
        slots_today = plan_day([r], now.date(), svc.calendar)[0]
        return {
            **r.model_dump(),
            "schedule_text": r.schedule.describe(),
            "single_view": r.page_type in ("single_view", "options_flow"),
            "custom_views": r.page_type == "calendar_tabs",
            "next_slot": s.isoformat() if s else None,
            "downloads_today": slots_today["downloads"],
            "last_download": last["downloaded_at"] if last else None,
            "health": _row(health),
        }

    @app.get("/api/reports")
    def reports():
        now = datetime.now(svc.calendar.tz)
        return [_report_info(r, now) for r in svc.register.reports]

    @app.get("/api/today")
    def today():
        """Today's slots for active reports with their outcome, for the schedule timeline."""
        from ..scheduler import slots_for_day
        now = datetime.now(svc.calendar.tz)
        d = now.date()
        start = datetime.combine(d, datetime.min.time(), svc.calendar.tz).isoformat()
        rows = svc.db.query("SELECT report_id, view, slot_time, state FROM jobs WHERE manual=0 AND slot_time>=?", (start,))
        states: dict[tuple[str, str], list[str]] = {}
        for r in rows:
            states.setdefault((r["report_id"], r["slot_time"][:16]), []).append(r["state"])
        out = []
        for r in svc.register.reports:
            if not r.active:
                continue
            # Today's calendar slots: an overnight window that started yesterday contributes
            # its after-midnight slots; tonight's after-midnight slots belong to tomorrow.
            day_slots = [s for dd in (d - timedelta(days=1), d) for s in slots_for_day(r.schedule, dd, svc.calendar)
                         if s.date() == d]
            for s in day_slots:
                st = states.get((r.id, s.isoformat()[:16]), [])
                if not st:
                    status = "upcoming" if s > now else "missed"
                elif any(x in ("FAILED", "QUARANTINED") for x in st):
                    status = "failed"
                elif all(x == "SKIPPED" for x in st):
                    status = "skipped"
                elif all(x in ("SUCCESS", "SKIPPED") for x in st):
                    status = "done"
                else:
                    status = "running"
                out.append({"time": s.isoformat(), "report_id": r.id, "name": r.name, "priority": r.priority,
                            "views": len(r.views), "status": status})
        o, c = svc.calendar.session_open(d), svc.calendar.session_close(d)
        return {"date": d.isoformat(), "now": now.isoformat(timespec="seconds"),
                "trading_day": svc.calendar.is_trading_day(d),
                "open": o.isoformat() if o else None, "close": c.isoformat() if c else None, "slots": out}

    @app.get("/api/plan")
    def plan(day: Optional[str] = None):
        if day:
            d = date.fromisoformat(day)
        else:  # today, or the next trading day on weekends and holidays
            d = datetime.now(svc.calendar.tz).date()
            if not svc.calendar.is_trading_day(d):
                d = svc.calendar.next_trading_day(d)
        rows = plan_day(svc.register.reports, d, svc.calendar)
        total = sum(r["downloads"] for r in rows)
        q = svc.settings.quota
        return {"date": d.isoformat(), "trading_day": svc.calendar.is_trading_day(d), "rows": rows, "total": total,
                "cap": q.daily_cap, "safety_reserve": q.safety_reserve, "fits": total <= q.daily_cap - q.safety_reserve}

    @app.patch("/api/reports/{report_id}")
    def patch_report(report_id: str, patch: ReportPatch):
        reg = svc.register
        current = reg.get(report_id)
        if current is None:
            raise HTTPException(404, f"unknown report {report_id}")
        data = current.model_dump()
        for field in ("name", "description", "notes", "enabled", "email_covered", "priority", "views", "schedule"):
            v = getattr(patch, field)
            if v is not None:
                data[field] = v
        try:
            updated = Report.model_validate(data)
            new_reg = Register(reports=[updated if r.id == report_id else r for r in reg.reports])
        except Exception as e:
            raise HTTPException(422, str(e))
        d = datetime.now(svc.calendar.tz).date()
        # Preview on the next trading day so weekend edits still show the weekday impact.
        preview_day = d if svc.calendar.is_trading_day(d) else svc.calendar.next_trading_day(d)
        total_before = sum(r["downloads"] for r in plan_day(reg.reports, preview_day, svc.calendar))
        total_after = sum(r["downloads"] for r in plan_day(new_reg.reports, preview_day, svc.calendar))
        q = svc.settings.quota
        result = {"preview_day": preview_day.isoformat(), "planned_before": total_before, "planned_after": total_after,
                  "cap": q.daily_cap, "safety_reserve": q.safety_reserve,
                  "fits": total_after <= q.daily_cap - q.safety_reserve, "saved": False}
        if not patch.dry_run:
            only_enabled = all(getattr(patch, f) is None for f in
                               ("name", "description", "notes", "email_covered", "priority", "views", "schedule"))
            try:
                if only_enabled and patch.enabled is not None:
                    svc.set_enabled({report_id: patch.enabled})
                else:
                    svc.update_report(updated)
            except ConfigError as e:
                raise HTTPException(422, str(e))
            result["saved"] = True
        return result

    @app.post("/api/reports/bulk")
    def bulk_enable(req: BulkEnable):
        reg = svc.register
        unknown = [i for i in req.ids if reg.get(i) is None]
        if unknown:
            raise HTTPException(404, f"unknown reports: {unknown}")
        new_reports = []
        for r in reg.reports:
            if r.id in req.ids:
                r = r.model_copy(update={"enabled": req.enabled})
            new_reports.append(r)
        d = datetime.now(svc.calendar.tz).date()
        preview_day = d if svc.calendar.is_trading_day(d) else svc.calendar.next_trading_day(d)
        before = sum(x["downloads"] for x in plan_day(reg.reports, preview_day, svc.calendar))
        after = sum(x["downloads"] for x in plan_day(new_reports, preview_day, svc.calendar))
        q = svc.settings.quota
        res = {"preview_day": preview_day.isoformat(), "planned_before": before, "planned_after": after,
               "cap": q.daily_cap, "safety_reserve": q.safety_reserve,
               "fits": after <= q.daily_cap - q.safety_reserve, "saved": False}
        if not req.dry_run:
            try:
                svc.set_enabled({i: req.enabled for i in req.ids})
            except ConfigError as e:
                raise HTTPException(422, str(e))
            res["saved"] = True
        return res

    @app.get("/api/settings")
    def get_settings():
        from ..config import load_settings
        on_disk = load_settings(svc.config_dir).model_dump()
        running = svc.settings.model_dump()
        def pick(d, key):
            for part in key.split("."):
                d = d.get(part) if isinstance(d, dict) else None
            return d
        fields = []
        for key, (typ, label) in EDITABLE_SETTINGS.items():
            fields.append({"key": key, "label": label, "type": typ.__name__,
                           "value": pick(on_disk, key), "running": pick(running, key)})
        return {"fields": fields, "restart_needed": any(f["value"] != f["running"] for f in fields),
                "file": str(svc.config_dir / "settings.yaml")}

    @app.put("/api/settings")
    def put_settings(req: SettingsChange):
        try:
            update_settings_file(req.changes, svc.config_dir)
        except ConfigError as e:
            raise HTTPException(422, str(e))
        svc.notifier.event("info", "config", f"settings changed: {', '.join(req.changes)} (restart to apply)")
        return get_settings()

    @app.post("/api/reports/{report_id}/reset")
    def reset_report(report_id: str):
        svc.reset_report_health(report_id)
        return {"ok": True}

    @app.post("/api/download")
    def manual_download(req: DownloadRequest):
        try:
            job_id = svc.enqueue_manual(req.report_id, req.view)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"job_id": job_id}

    @app.post("/api/control/{action}")
    def control(action: str):
        if action == "pause":
            svc.pause()
        elif action == "resume":
            svc.resume()
        elif action == "stop":
            svc.stop()
        elif action == "restart":
            svc.restart()
        else:
            raise HTTPException(404, "unknown action")
        return {"status": svc.status()}

    return app


class ApiServer:
    """Runs uvicorn in a background thread."""

    def __init__(self, svc: "Service"):
        import uvicorn
        cfg = uvicorn.Config(create_app(svc), host=svc.settings.api.host, port=svc.settings.api.port,
                             log_level="warning", access_log=False)
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, name="api", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.should_exit = True
