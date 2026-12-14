"""Worker: runs one job at a time through the browser, quota guard and file pipeline."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

from .browser.adapters import AdapterError, NothingToCollect
from .browser.guard import GuardResult, GuardState
from .jobs import (FAILED, PENDING, QUARANTINED, RESERVED, RUNNING, SKIPPED, SUCCESS, VALIDATING)
from .quota import QuotaExhausted
from .scheduler import collection_cost, max_delay, remaining_demand
from .storage.db import utcnow_iso

if TYPE_CHECKING:
    from .browser.session import BrowserDriver
    from .service import Service

log = logging.getLogger(__name__)


class Worker:
    def __init__(self, service: "Service", driver: "BrowserDriver"):
        self.svc = service
        self.driver = driver
        self.last_download_at: float = 0.0
        self.jobs_since_restart = 0
        self.browser_started = False
        self.last_activity = time.monotonic()

    # ---- browser lifecycle ---------------------------------------------------
    def ensure_browser(self) -> None:
        if not self.browser_started:
            self.driver.start()
            self.browser_started = True
            self.jobs_since_restart = 0
            return
        restart_after = self.svc.settings.browser.restart_after_jobs
        if not self.driver.healthy() or (restart_after and self.jobs_since_restart >= restart_after):
            self.svc.notifier.event("warning", "watchdog", "restarting the browser")
            try:
                self.driver.restart()
            except Exception as e:
                self.svc.notifier.event("error", "watchdog", f"browser restart failed: {e}")
                raise
            self.jobs_since_restart = 0

    def shutdown(self) -> None:
        if self.browser_started:
            try:
                self.driver.stop()
            finally:
                self.browser_started = False

    # ---- main loop -------------------------------------------------------------
    def run_forever(self) -> None:
        svc = self.svc
        while not svc.stop_event.is_set():
            svc.heartbeat()
            self.run_browser_tasks()
            # Pause stops scheduled collection; Download Now (manual jobs) still runs.
            job = svc.jobs.next_pending(exclude_reports=tuple(svc.broken_reports()), manual_only=svc.is_paused())
            if job is None:
                self.close_if_idle()
                svc.stop_event.wait(1.0)
                continue
            self.last_activity = time.monotonic()
            try:
                self.ensure_browser()
            except Exception as e:
                svc.notifier.alert("Browser problem", f"could not start the browser: {e}", key="browser")
                svc.stop_event.wait(30)
                continue
            self.pace()
            if svc.stop_event.is_set():
                break
            self.run_job(job)

    def close_if_idle(self) -> bool:
        """Release the browser's memory when nothing has run for a while (scope 13:
        efficient on 8 GB computers). It starts again for the next job."""
        minutes = self.svc.settings.browser.idle_close_minutes
        if not minutes or not self.browser_started:
            return False
        if time.monotonic() - self.last_activity < minutes * 60:
            return False
        self.shutdown()
        self.svc.notifier.event("info", "worker", f"browser closed after {minutes} idle minutes to free memory")
        return True

    def run_browser_tasks(self) -> int:
        """Symbol lookups and previews queued by the dashboard. They use no downloads,
        so they also run while collection is paused."""
        import queue
        n = 0
        while True:
            try:
                fn, fut = self.svc.browser_tasks.get_nowait()
            except queue.Empty:
                return n
            self.last_activity = time.monotonic()
            if fut.set_running_or_notify_cancel():
                try:
                    self.ensure_browser()
                    fut.set_result(self.driver.run_task(fn))
                except BaseException as e:
                    fut.set_exception(e)
            n += 1

    def pace(self) -> None:
        gap = self.svc.settings.browser.min_gap_seconds
        wait = self.last_download_at + gap - time.monotonic()
        if wait > 0:
            self.svc.stop_event.wait(wait)

    # ---- one job -----------------------------------------------------------------
    def run_job(self, job) -> str:
        svc = self.svc
        job_id = job["id"]
        report = svc.register.get(job["report_id"])
        view = job["view"]
        manual = bool(job["manual"])

        if report is None:
            svc.jobs.set_state(job_id, SKIPPED, reason="report no longer in register")
            return SKIPPED
        if not manual and not report.active:
            svc.jobs.set_state(job_id, SKIPPED, reason="disabled" if not report.enabled else "covered by email")
            return SKIPPED
        if view not in report.views and not manual:
            svc.jobs.set_state(job_id, SKIPPED, reason=f"view {view!r} no longer configured")
            return SKIPPED
        if not manual:
            # A slot that waited too long (collector paused or stopped) is stale: skip it
            # rather than spend a download on an out-of-date snapshot. Retries get their
            # back-off time on top of the normal allowance.
            slot = datetime.fromisoformat(job["slot_time"])
            late = svc.now() - slot
            allowed = max_delay(report.schedule) + timedelta(seconds=sum(svc.settings.retry.backoff_seconds))
            if late > allowed:
                svc.jobs.set_state(job_id, SKIPPED,
                                   reason=f"too late: slot was {int(late.total_seconds() // 60)} min ago")
                return SKIPPED
        if not manual and svc.site_limit_reached():
            svc.jobs.set_state(job_id, SKIPPED, reason="Barchart reported its download limit")
            return SKIPPED

        # ---- quota -------------------------------------------------------------
        # Only collections that use a download reserve one (a CSV download, or text /
        # screenshots when settings say those count).
        res_id = None
        if collection_cost(report):
            keep_free = 0
            if not manual:
                now_local = svc.now()
                keep_free = remaining_demand(svc.register.reports, now_local, svc.calendar,
                                             max_priority=report.priority - 1)
            try:
                res_id = svc.quota.reserve(job_id, manual=manual, keep_free=keep_free)
            except QuotaExhausted as e:
                svc.jobs.set_state(job_id, SKIPPED, reason=f"quota: {e}")
                svc.notifier.event("warning", "quota", f"skipped {report.id}/{view}: {e}", job_id)
                return SKIPPED
        q_release = (lambda: svc.quota.release(res_id)) if res_id else (lambda: None)
        q_confirm = (lambda: svc.quota.confirm(res_id)) if res_id else (lambda: None)
        q_uncertain = (lambda: svc.quota.mark_uncertain(res_id)) if res_id else (lambda: None)

        attempts = job["attempts"] + 1
        svc.jobs.set_state(job_id, RESERVED, reservation_id=res_id, attempts=attempts, clicked_at=None)
        svc.set_current_job(job_id, f"{report.name} / {view}")
        clicked = {"v": False}

        def on_click():
            clicked["v"] = True
            svc.jobs.mark_clicked(job_id)

        staged = None
        extras: dict = {}
        try:
            svc.jobs.set_state(job_id, RUNNING)
            guard = self.driver.open_report(report, view)
            if guard.needs_person:
                q_release()
                svc.jobs.set_state(job_id, PENDING, attempts=attempts - 1, reservation_id=None)
                self.wait_for_person(guard, report.name)
                return PENDING
            view_status = self.driver.prepare_view(report, view)
            capture_info = {"page_url": self.driver.current_url()}
            if report.collects_csv:
                staged = self.driver.download(
                    report, view, dest_for=lambda name: svc.files.staging_path(job_id, name), on_click=on_click)
                self.last_download_at = time.monotonic()
            if "text" in report.methods:
                data = self.driver.capture_text(report, view)
                data = {"report": report.name, "symbol": report.symbol, "view": view, "params": report.params or None,
                        "captured_at": svc.now().isoformat(timespec="seconds"), "timezone": svc.settings.timezone,
                        "view_check": view_status, **data}
                path = svc.files.staging_path(job_id, "capture.json")
                path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
                extras["text"] = path
            if "png" in report.methods:
                png, region = self.driver.capture_png(report, view)
                path = svc.files.staging_path(job_id, "capture.png")
                path.write_bytes(png)
                extras["png"] = path
                capture_info["screenshot_region"] = region
            q_confirm()
            self.jobs_since_restart += 1
            downloaded_at = svc.now()

            svc.jobs.set_state(job_id, VALIDATING)
            job_row = svc.jobs.get(job_id)
            result = svc.pipeline.process(job_row, report, staged, downloaded_at, view_status,
                                          screenshot=None, extras=extras, capture_info=capture_info)
            if result.ok:
                svc.jobs.set_state(job_id, SUCCESS, file_path=str(result.file_path), last_error=None)
                svc.record_success(report.id)
                kinds = "+".join(result.files) if result.files else "csv"
                msg = f"{report.id}/{view}: {result.row_count} rows ({kinds}) -> {result.file_path.name}"
                if result.identical_to_previous:
                    msg += " (identical to previous snapshot)"
                svc.notifier.event("info", "worker", msg, job_id)
                if result.schema_changed:
                    svc.notifier.alert("Column layout changed",
                                       f"{report.name} / {view}: Barchart changed the columns. GCIP parsers may need an update.",
                                       key=f"schema:{report.id}:{view}", level="warning")
                svc.check_low_quota()
                return SUCCESS
            # invalid file: already quarantined by the pipeline
            return self._handle_failure(job_id, report, attempts, f"invalid file: {result.reason}",
                                        quarantined=True)
        except NothingToCollect as e:
            q_release()
            for pth in [staged, *extras.values()]:
                if pth is not None and pth.exists():
                    pth.unlink()
            svc.jobs.set_state(job_id, SKIPPED, reason=f"nothing to collect: {e}"[:500])
            svc.notifier.event("info", "worker", f"{report.id}/{view}: skipped, {e}", job_id)
            return SKIPPED
        except Exception as e:
            if clicked["v"]:
                if staged is None:
                    q_uncertain()   # clicked, but no file arrived: count it
                else:
                    q_confirm()
                self.last_download_at = time.monotonic()
            else:
                q_release()
            # Was the real cause a session problem?
            guard = self._safe_guard()
            if guard.needs_person:
                svc.jobs.set_state(job_id, PENDING, attempts=attempts - 1, reservation_id=None,
                                   last_error=f"{type(e).__name__}: {e}"[:1000])
                self.wait_for_person(guard, report.name)
                return PENDING
            if guard.state == GuardState.SITE_LIMIT:
                svc.mark_site_limit(guard.detail)
                svc.jobs.set_state(job_id, SKIPPED, reason="Barchart reported its download limit")
                return SKIPPED
            shot = self.driver.screenshot()
            err = f"{type(e).__name__}: {e}"
            svc.files.quarantine_file(staged if staged and staged.exists() else None, job_id, err,
                                      {"report_id": report.id, "view": view, "url": report.url}, shot)
            if not isinstance(e, AdapterError):
                log.exception("job %s failed", job_id)
            return self._handle_failure(job_id, report, attempts, err, quarantined=False)
        finally:
            svc.set_current_job(None, None)

    def _safe_guard(self) -> GuardResult:
        try:
            return self.driver.check_guard()
        except Exception:
            return GuardResult(GuardState.OK)

    def _handle_failure(self, job_id: int, report, attempts: int, error: str, quarantined: bool) -> str:
        svc = self.svc
        r = svc.settings.retry
        broken = svc.record_failure(report.id, error)
        if attempts < r.max_attempts and not broken:
            delay = r.backoff_seconds[min(attempts - 1, len(r.backoff_seconds) - 1)] if r.backoff_seconds else 60
            svc.jobs.schedule_retry(job_id, delay, error)
            svc.notifier.event("warning", "worker", f"{report.id}: attempt {attempts} failed, retry in {delay}s: {error}", job_id)
            return PENDING
        state = QUARANTINED if quarantined else FAILED
        svc.jobs.set_state(job_id, state, last_error=error[:1000])
        svc.notifier.event("error", "worker", f"{report.id}: {state.lower()} after {attempts} attempt(s): {error}", job_id)
        return state

    # ---- session guard pause -------------------------------------------------------
    def wait_for_person(self, guard: GuardResult, context: str) -> None:
        svc = self.svc
        what = {
            GuardState.LOGIN_REQUIRED: "Barchart needs you to log in",
            GuardState.VERIFICATION: "Barchart is showing a security check",
            GuardState.ACCESS_DENIED: "Barchart is denying access to a page",
        }.get(guard.state, "Barchart needs attention")
        svc.set_attention(f"{what} ({guard.detail})")
        svc.notifier.alert("Action needed", f"{what}. Please complete it in the collector's browser window. "
                                            f"Collection is paused and will resume automatically.", key="attention")
        self.driver.bring_to_front()
        poll = svc.settings.session_poll_seconds
        while not svc.stop_event.is_set():
            if svc.attention_override.is_set():
                svc.attention_override.clear()
                break
            svc.stop_event.wait(poll)
            svc.heartbeat()
            g = self._safe_guard()
            if g.ok or g.state == GuardState.SITE_LIMIT:
                break
        svc.clear_attention()
        svc.notifier.event("info", "guard", "page is normal again; collection resumed")
