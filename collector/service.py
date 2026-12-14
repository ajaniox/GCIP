"""Service: wires the components together and runs the scheduler thread."""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .config import (DEFAULT_CONFIG_DIR, ConfigError, Register, Settings, TemplateSet, load_register,
                     load_settings, load_templates, save_register, save_templates, set_enabled_in_file,
                     replace_report_in_file)
from .jobs import (FAILED, PENDING, QUARANTINED, RESERVED, RUNNING, SKIPPED, SUCCESS, VALIDATING, JobStore)
from .market_calendar import MarketCalendar
from .notify import Notifier
from .pipeline import FilePipeline
from .quota import QuotaGuard
from .scheduler import due_jobs, slot_key
from .storage.db import Database, utcnow_iso
from .storage.files import FileStore
from .symbols import SymbolStore, build_symbol_reports

log = logging.getLogger(__name__)


class Service:
    def __init__(self, config_dir: Path = DEFAULT_CONFIG_DIR, settings: Optional[Settings] = None,
                 register: Optional[Register] = None):
        self.config_dir = Path(config_dir)
        self.settings = settings or load_settings(self.config_dir)
        self._static = register or load_register(self.config_dir)
        self._register_mtime = self._mtime()
        self._templates_mtime = self._mtime("templates.yaml")
        self._lock = threading.RLock()
        try:
            self.templates: TemplateSet = load_templates(self.config_dir)
        except ConfigError as e:
            log.error("%s", e)
            self.templates = TemplateSet()
        self.symbol_problems: list[str] = []
        # Work that must run on the worker's browser thread (symbol lookup, previews).
        import queue as _queue
        self.browser_tasks: "_queue.Queue" = _queue.Queue()

        self.db = Database(self.settings.database_path)
        self.calendar = MarketCalendar(self.settings.timezone)
        self.quota = QuotaGuard(self.db, self.settings.quota, self.settings.timezone)
        self.jobs = JobStore(self.db)
        st = self.settings.storage
        self.files = FileStore(self.settings.data_root_path, st.filename_pattern,
                               [self.settings.path(d) for d in (st.onedrive_dir, st.external_dir) if d])
        self.pipeline = FilePipeline(self.db, self.files, self.settings)
        self.notifier = Notifier(self.db, self.settings.notifications, outbox_root=self.settings.path("."))
        self.symbols = SymbolStore(self.db)
        from .scheduler import configure_costs
        configure_costs(self.settings.quota.text_counts, self.settings.quota.screenshot_counts)
        self._register = self._combine(self._static)

        self.stop_event = threading.Event()
        self.attention_override = threading.Event()
        self._scheduler_thread: Optional[threading.Thread] = None
        self._low_quota_warned_day: Optional[str] = None

    def now(self) -> datetime:
        """Current exchange-local time (overridable in tests)."""
        return datetime.now(self.calendar.tz)

    # ---- register (hot reload) ----------------------------------------------
    def _mtime(self, name: str = "reports.yaml") -> float:
        p = self.config_dir / name
        return p.stat().st_mtime if p.exists() else 0.0

    def _combine(self, static: Register) -> Register:
        """reports.yaml plus the reports generated from symbol targets and watchlists."""
        symbol_reports, problems = build_symbol_reports(self.templates, self.symbols)
        taken = {r.id for r in static.reports}
        clash = [r.id for r in symbol_reports if r.id in taken]
        self.symbol_problems = problems + [f"symbol report id {i} clashes with reports.yaml" for i in clash]
        return Register(reports=list(static.reports) + [r for r in symbol_reports if r.id not in taken])

    def rebuild_register(self) -> Register:
        """Call after targets, watchlists or templates change."""
        with self._lock:
            self._register = self._combine(self._static)
            return self._register

    def save_templates(self, ts: TemplateSet) -> None:
        with self._lock:
            save_templates(ts, self.config_dir)
            self.templates = ts
            self._templates_mtime = self._mtime("templates.yaml")
            self._register = self._combine(self._static)
        self.notifier.event("info", "config", "templates updated from the dashboard")

    def run_in_browser(self, fn, timeout: float = 180.0):
        """Run fn(page) on the worker's browser thread (between downloads) and return its result."""
        from concurrent.futures import Future
        fut: Future = Future()
        self.browser_tasks.put((fn, fut))
        return fut.result(timeout=timeout)

    @property
    def register(self) -> Register:
        with self._lock:
            return self._register

    def reload_register_if_changed(self) -> bool:
        changed = False
        tm = self._mtime("templates.yaml")
        if tm != self._templates_mtime:
            self._templates_mtime = tm
            try:
                ts = load_templates(self.config_dir)
                with self._lock:
                    self.templates = ts
                changed = True
                self.notifier.event("info", "config", f"templates reloaded ({len(ts.templates)})")
            except ConfigError as e:
                self.notifier.alert("Templates error", str(e), key="templates")
        m = self._mtime()
        if m != self._register_mtime:
            self._register_mtime = m
            try:
                static = load_register(self.config_dir)
                with self._lock:
                    self._static = static
                changed = True
                self.notifier.event("info", "config", f"report register reloaded ({len(static.reports)} reports)")
            except ConfigError as e:
                self.notifier.alert("Report register error", str(e), key="register")
        if changed:
            self.rebuild_register()
        return changed

    def replace_register(self, reg: Register) -> None:
        with self._lock:
            static = Register(reports=[r for r in reg.reports if r.source == "register"])
            save_register(static, self.config_dir)
            self._static = static
            self._register = self._combine(static)
            self._register_mtime = self._mtime()
        self.notifier.event("info", "config", "report register updated from the dashboard")

    def set_enabled(self, changes: dict[str, bool]) -> Register:
        with self._lock:
            symbol_ids = {r.id for r in self._register.reports if r.source == "symbol"}
            file_changes = {k: v for k, v in changes.items() if k not in symbol_ids}
            if file_changes:
                self._static = set_enabled_in_file(file_changes, self.config_dir)
                self._register_mtime = self._mtime()
            for rid in set(changes) & symbol_ids:
                self._symbol_target_for(rid, enabled=changes[rid])
            self._register = self._combine(self._static)
            reg = self._register
        on = [k for k, v in changes.items() if v]
        off = [k for k, v in changes.items() if not v]
        self.notifier.event("info", "config", f"reports switched on: {len(on)}, off: {len(off)}",
                            data={"on": on, "off": off})
        return reg

    def update_report(self, report) -> Register:
        """Save one edited report (line-preserving) and reload the register."""
        with self._lock:
            if report.source == "symbol":
                self._symbol_target_for(report.id, schedule=report.schedule.model_dump(exclude_none=True),
                                        views=report.views, methods=report.methods, priority=report.priority,
                                        enabled=report.enabled)
            else:
                self._static = replace_report_in_file(report, self.config_dir)
                self._register_mtime = self._mtime()
            self._register = self._combine(self._static)
            reg = self._register
        self.notifier.event("info", "config", f"report {report.id} updated from the dashboard")
        return reg

    def add_report(self, report) -> Register:
        """Add New Report: append to reports.yaml and reload."""
        from .config import add_report_to_file
        with self._lock:
            self._static = add_report_to_file(report, self.config_dir)
            self._register_mtime = self._mtime()
            self._register = self._combine(self._static)
        self.notifier.event("info", "config", f"report {report.id} added from the dashboard")
        return self._register

    def delete_report(self, report_id: str) -> Register:
        from .config import delete_report_from_file
        with self._lock:
            current = self._register.get(report_id)
            if current is not None and current.source == "symbol":
                raise ConfigError("symbol reports are removed from the Symbols or Watchlists page")
            self._static = delete_report_from_file(report_id, self.config_dir)
            self._register_mtime = self._mtime()
            self._register = self._combine(self._static)
        self.jobs.skip_pending_for_report(report_id, "report deleted")
        self.notifier.event("info", "config", f"report {report_id} deleted from the dashboard")
        return self._register

    def _symbol_target_for(self, report_id: str, **changes) -> int:
        """Save changes to a symbol report. A report that came from a watchlist gets its
        own target (a per-symbol override), so the change applies to that symbol only."""
        current = self._register.get(report_id)
        if current is None or current.source != "symbol":
            raise ConfigError(f"{report_id} is not a symbol report")
        t = self.templates.get(current.template)

        def own(params):
            return {k: v for k, v in params.items() if t is None or t.params.get(k) != v}

        params = own(current.params)
        for tg in self.symbols.targets():
            if tg["template_id"] == current.template and tg["symbol"] == current.symbol and own(tg["params"]) == params:
                self.symbols.update_target(tg["id"], **changes)
                return tg["id"]
        base = dict(schedule=current.schedule.model_dump(exclude_none=True), views=current.views,
                    methods=current.methods, priority=current.priority, enabled=current.enabled)
        base.update(changes)
        return self.symbols.add_target(current.template, current.symbol, params=params, **base)

    def restart(self) -> None:
        """Start a fresh collector process (it waits for this one to exit) and stop this one."""
        import subprocess, sys
        from .config import PROJECT_ROOT
        exe = sys.executable
        args = [exe, "-m", "collector", "--config", str(self.config_dir), "run", "--wait-lock", "90"]
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if exe.lower().endswith("python.exe") else 0
        subprocess.Popen(args, cwd=str(PROJECT_ROOT), creationflags=flags)
        self.notifier.event("info", "control", "restart requested from the dashboard")
        self.stop()

    # ---- runtime state ------------------------------------------------------------
    def heartbeat(self) -> None:
        self.db.set_state("heartbeat", utcnow_iso())

    def status(self) -> str:
        if self.stop_event.is_set():
            return "stopped"
        if self.db.get_state("attention"):
            return "needs_attention"
        if self.is_paused():
            return "paused"
        return "running"

    def is_paused(self) -> bool:
        return bool(self.db.get_state("paused", False))

    def pause(self, reason: str = "paused from dashboard") -> None:
        self.db.set_state("paused", True)
        self.db.set_state("paused_reason", reason)
        self.notifier.event("info", "control", f"collection paused: {reason}")

    def resume(self) -> None:
        self.db.set_state("paused", False)
        self.db.set_state("paused_reason", None)
        if self.db.get_state("attention"):
            self.attention_override.set()
        self.notifier.event("info", "control", "collection resumed")

    def stop(self) -> None:
        self.notifier.event("info", "control", "collector stopping")
        self.stop_event.set()

    def set_attention(self, reason: str) -> None:
        self.db.set_state("attention", reason)

    def clear_attention(self) -> None:
        self.db.set_state("attention", None)

    def set_current_job(self, job_id: Optional[int], label: Optional[str]) -> None:
        self.db.set_state("current_job", {"id": job_id, "label": label, "since": utcnow_iso()} if job_id else None)

    # ---- site limit -----------------------------------------------------------------
    def mark_site_limit(self, detail: str) -> None:
        day = self.quota.quota_day()
        self.db.set_state("site_limit_day", day)
        self.notifier.alert("Barchart download limit", f"Barchart reports that the daily download limit is reached "
                            f"({detail}). Scheduled downloads are stopped until the allowance resets.",
                            key="site_limit")

    def site_limit_reached(self) -> bool:
        return self.db.get_state("site_limit_day") == self.quota.quota_day()

    def check_low_quota(self) -> None:
        st = self.quota.status()
        thr = self.settings.notifications.low_quota_warning
        if st.remaining <= thr and self._low_quota_warned_day != st.quota_day:
            self._low_quota_warned_day = st.quota_day
            self.notifier.alert("Low download allowance", f"{st.remaining} downloads left today ({st.used}/{st.cap} used).",
                                key="low_quota", level="warning")

    # ---- report health / circuit breaker ----------------------------------------------
    def record_success(self, report_id: str) -> None:
        self.db.execute(
            "INSERT INTO report_health(report_id, consecutive_failures, last_success_at) VALUES(?,0,?) "
            "ON CONFLICT(report_id) DO UPDATE SET consecutive_failures=0, paused_until=NULL, last_success_at=excluded.last_success_at",
            (report_id, utcnow_iso()))

    def record_failure(self, report_id: str, error: str) -> bool:
        """Returns True if the circuit breaker tripped for this report."""
        self.db.execute(
            "INSERT INTO report_health(report_id, consecutive_failures, last_error) VALUES(?,1,?) "
            "ON CONFLICT(report_id) DO UPDATE SET consecutive_failures=consecutive_failures+1, last_error=excluded.last_error",
            (report_id, error[:1000]))
        row = self.db.one("SELECT consecutive_failures FROM report_health WHERE report_id=?", (report_id,))
        r = self.settings.retry
        if row and row["consecutive_failures"] >= r.circuit_breaker_failures:
            until = (datetime.now(timezone.utc) + timedelta(minutes=r.circuit_breaker_cooldown_minutes)).isoformat(timespec="seconds")
            self.db.execute("UPDATE report_health SET paused_until=?, consecutive_failures=0 WHERE report_id=?",
                            (until, report_id))
            self.notifier.alert("Report paused", f"{report_id} failed {row['consecutive_failures']} times in a row; "
                                f"paused for {r.circuit_breaker_cooldown_minutes} minutes. Last error: {error[:200]}",
                                key=f"breaker:{report_id}", level="warning")
            return True
        return False

    def broken_reports(self) -> list[str]:
        now = utcnow_iso()
        rows = self.db.query("SELECT report_id FROM report_health WHERE paused_until IS NOT NULL AND paused_until>?", (now,))
        return [r["report_id"] for r in rows]

    def reset_report_health(self, report_id: str) -> None:
        self.db.execute("UPDATE report_health SET paused_until=NULL, consecutive_failures=0 WHERE report_id=?", (report_id,))

    # ---- scheduling -------------------------------------------------------------------
    def schedule_tick(self, now: Optional[datetime] = None) -> int:
        """Create jobs for due slots. Returns the number of new jobs."""
        now = now or self.now()
        created = 0
        for j in due_jobs(self.register.reports, now, self.calendar):
            self.jobs.supersede_stale(j["report_id"], j["view"], j["slot_time"])
            if self.jobs.enqueue(j["slot_key"], j["report_id"], j["view"], j["slot_time"], j["priority"]) is not None:
                created += 1
        return created

    def enqueue_manual(self, report_id: str, view: str) -> int:
        report = self.register.get(report_id)
        if report is None:
            raise ValueError(f"unknown report {report_id!r}")
        if view not in report.views:
            raise ValueError(f"view {view!r} is not configured for {report_id}")
        now = datetime.now(self.calendar.tz)
        key = "manual|" + slot_key(report_id, view, now) + f":{now:%S%f}"
        job_id = self.jobs.enqueue(key, report_id, view, now, priority=0, manual=True)
        self.notifier.event("info", "control", f"manual download queued: {report_id}/{view}", job_id)
        return job_id

    COPY_RETRY_SECONDS = 300

    def retry_copies(self) -> None:
        """Retry copies to OneDrive / the external folder; alert once while they keep failing."""
        ok, bad = self.pipeline.retry_copies()
        if ok:
            self.notifier.event("info", "storage", f"{ok} file(s) copied to extra destinations after a retry")
        if bad:
            row = self.db.one("SELECT dest, last_error FROM copy_pending ORDER BY id DESC LIMIT 1")
            self.notifier.alert("Copy to OneDrive / external folder failing",
                                f"{bad} file(s) could not be copied (collection continues; retried every "
                                f"{self.COPY_RETRY_SECONDS // 60} min). Last error: {row['last_error'] if row else ''}",
                                key="copy_failing", level="warning", min_interval_s=3600)

    def _scheduler_loop(self) -> None:
        tick = self.settings.scheduler_tick_seconds
        last_housekeeping = None
        last_copy_retry = 0.0
        while not self.stop_event.is_set():
            try:
                self.reload_register_if_changed()
                n = self.schedule_tick()
                if n:
                    log.info("scheduler queued %d job(s)", n)
                if self.files.copy_dirs and _time.monotonic() - last_copy_retry >= self.COPY_RETRY_SECONDS:
                    last_copy_retry = _time.monotonic()
                    self.retry_copies()
                today = datetime.now().date()
                if last_housekeeping != today:
                    last_housekeeping = today
                    self.files.prune_quarantine(self.settings.quarantine_retention_days)
            except Exception as e:
                log.exception("scheduler error")
                self.notifier.event("error", "scheduler", f"scheduler error: {e}")
            self.stop_event.wait(tick)

    def start_scheduler(self) -> None:
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, name="scheduler", daemon=True)
        self._scheduler_thread.start()

    # ---- recovery after restart -----------------------------------------------------------
    def recover(self) -> dict:
        """Resolve jobs that were in flight when the collector stopped."""
        summary = {"published": 0, "requeued": 0, "failed": 0, "released": 0, "uncertain": 0}
        for job in self.jobs.interrupted():
            job_id, res_id = job["id"], job["reservation_id"]
            # Only a downloaded file can be recovered (text and screenshot captures are redone).
            staged = [s for s in self.files.staged_files_for_job(job_id)
                      if not self.files.barchart_name(s).startswith("capture.")]
            report = self.register.get(job["report_id"])
            if job["clicked_at"]:
                if staged and report is not None:
                    if res_id:
                        self.quota.confirm(res_id)
                    result = self.pipeline.process(job, report, staged[-1], datetime.now(self.calendar.tz), "unknown")
                    if result.ok:
                        self.jobs.set_state(job_id, SUCCESS, file_path=str(result.file_path),
                                            reason="recovered after restart")
                        summary["published"] += 1
                        continue
                    self.jobs.set_state(job_id, QUARANTINED, last_error=f"recovered file invalid: {result.reason}")
                    summary["failed"] += 1
                    continue
                if res_id:
                    self.quota.mark_uncertain(res_id)
                    summary["uncertain"] += 1
            else:
                if res_id:
                    self.quota.release(res_id)
                    summary["released"] += 1
            if job["attempts"] < self.settings.retry.max_attempts:
                self.jobs.set_state(job_id, PENDING, reservation_id=None, clicked_at=None,
                                    last_error="interrupted by restart")
                summary["requeued"] += 1
            else:
                self.jobs.set_state(job_id, FAILED, last_error="interrupted by restart")
                summary["failed"] += 1
        # Any reservation still open has no running job behind it: count it (safe side).
        self.db.execute("UPDATE quota_ledger SET outcome='uncertain', resolved_at=? WHERE outcome='reserved'",
                        (utcnow_iso(),))
        self.files.clear_staging()
        self.clear_attention()
        self.set_current_job(None, None)
        if any(summary.values()):
            self.notifier.event("warning", "recovery", f"recovered after restart: {summary}")
        return summary
