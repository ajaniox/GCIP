"""Command line entry point.

    python -m collector run              start the collector (scheduler + worker + dashboard)
    python -m collector login            open the browser profile so you can log in to Barchart
    python -m collector once REPORT [--view VIEW]   download one report now (counts against the allowance)
    python -m collector plan [--date YYYY-MM-DD]    show the projected downloads for a day
    python -m collector check            validate settings.yaml and reports.yaml
    python -m collector status           print quota and recent activity
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import msvcrt
import os
import sys
import threading
import time
import webbrowser
from datetime import date, datetime
from pathlib import Path

from . import __version__
from .config import DEFAULT_CONFIG_DIR, ConfigError, load_register, load_settings

log = logging.getLogger("collector")

# pythonw.exe (used by the startup task) starts with sys.stdout/sys.stderr set to None. Libraries that
# touch them (uvicorn checks sys.stdout.isatty() while configuring its logging) then crash with no
# visible error, so give them a harmless stream. Errors are written to logs\collector.log instead.
NO_CONSOLE = sys.stdout is None or sys.stderr is None
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def setup_logging(log_dir: Path, verbose: bool = False) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = logging.handlers.TimedRotatingFileHandler(log_dir / "collector.log", when="midnight", backupCount=30,
                                                   encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if not NO_CONSOLE:  # pythonw.exe (Task Scheduler) has no console
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    for noisy in ("asyncio", "httpx", "uvicorn.error"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class SingleInstance:
    """Prevents two collectors from running (they would share one quota and one browser profile)."""

    def __init__(self, path: Path, wait_seconds: float = 0):
        self.path = path
        self.wait_seconds = wait_seconds
        self.fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+")
        deadline = time.monotonic() + self.wait_seconds
        while True:
            try:
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise SystemExit("Another collector is already running (lock: %s)." % self.path)
                time.sleep(1)
        self.fh.seek(0)
        self.fh.truncate()
        self.fh.write(str(os.getpid()))
        self.fh.flush()
        return self

    def __exit__(self, *exc):
        try:
            self.fh.seek(0)
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.fh.close()


def _make_service(config_dir: Path):
    from .service import Service
    return Service(config_dir)


def _make_driver(svc):
    from .browser.session import PlaywrightDriver
    return PlaywrightDriver(svc.settings.browser, svc.settings.profile_path, svc.files.staging)


# --------------------------------------------------------------------------
def cmd_run(args) -> int:
    settings = load_settings(args.config)
    setup_logging(settings.log_path, args.verbose)
    threading.excepthook = lambda a: log.error("unhandled error in thread %s", a.thread.name if a.thread else "?",
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    try:
        return _run(args, settings)
    except SystemExit as e:
        if e.code not in (None, 0):
            log.error("collector exited: %s", e.code)
        raise
    except Exception:
        log.exception("collector stopped because of an error")
        raise


def _run(args, settings) -> int:
    with SingleInstance(settings.database_path.parent / "collector.lock", wait_seconds=args.wait_lock):
        from .api.server import ApiServer
        from .worker import Worker
        svc = _make_service(args.config)
        log.info("GCIP Barchart Collector %s starting; data root %s", __version__, svc.settings.data_root_path)
        summary = svc.recover()
        log.info("recovery: %s", summary)
        svc.notifier.event("info", "service", f"collector {__version__} started")
        api = ApiServer(svc)
        api.start()
        url = f"http://{svc.settings.api.host}:{svc.settings.api.port}/"
        log.info("dashboard: %s", url)
        tray = None
        if not args.no_tray:
            from .tray import start_tray
            tray = start_tray(svc, url)
        if args.open_dashboard:
            webbrowser.open(url)
        svc.start_scheduler()
        worker = Worker(svc, _make_driver(svc))
        try:
            worker.run_forever()
        except KeyboardInterrupt:
            log.info("stopping (Ctrl+C)")
            svc.stop()
        finally:
            worker.shutdown()
            api.stop()
            if tray:
                tray.stop()
            svc.notifier.event("info", "service", "collector stopped")
    return 0


def cmd_login(args) -> int:
    settings = load_settings(args.config)
    from playwright.sync_api import sync_playwright
    profile = settings.profile_path
    profile.mkdir(parents=True, exist_ok=True)
    print(f"Opening the collector's browser profile: {profile}")
    print("Log in to Barchart in that window, then close the window (or press Enter here).")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(profile), headless=False, viewport={"width": 1400, "height": 950})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.barchart.com/login")
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            pass
        try:
            ctx.close()
        except Exception:
            pass
    print("Saved. The collector will reuse this login.")
    return 0


def cmd_once(args) -> int:
    settings = load_settings(args.config)
    setup_logging(settings.log_path, args.verbose)
    with SingleInstance(settings.database_path.parent / "collector.lock"):
        from .worker import Worker
        svc = _make_service(args.config)
        report = svc.register.get(args.report)
        if report is None:
            print(f"Unknown report {args.report!r}. Known: {', '.join(r.id for r in svc.register.reports)}")
            return 2
        views = [args.view] if args.view else report.views
        svc.recover()
        worker = Worker(svc, _make_driver(svc))
        try:
            worker.ensure_browser()
            for v in views:
                job_id = svc.enqueue_manual(report.id, v)
                worker.pace()
                state = worker.run_job(svc.jobs.get(job_id))
                row = svc.jobs.get(job_id)
                print(f"{report.id}/{v}: {state}  {row['file_path'] or row['last_error'] or row['reason'] or ''}")
        finally:
            worker.shutdown()
        q = svc.quota.status()
        print(f"Allowance today: {q.used} used, {q.remaining} remaining of {q.cap}")
    return 0


def cmd_plan(args) -> int:
    settings = load_settings(args.config)
    register = load_register(args.config)
    from .market_calendar import MarketCalendar
    from .scheduler import plan_day
    cal = MarketCalendar(settings.timezone)
    d = date.fromisoformat(args.date) if args.date else datetime.now(cal.tz).date()
    rows = plan_day(register.reports, d, cal)
    print(f"Planned downloads for {d} ({'trading day' if cal.is_trading_day(d) else 'no trading session'})")
    print(f"{'report':34} {'pri':>3} {'views':>5} {'slots':>5} {'downloads':>9}  schedule")
    for r in sorted(rows, key=lambda x: (x["priority"], x["report_id"])):
        flag = "" if r["active"] else "  (off)"
        print(f"{r['report_id'][:34]:34} {r['priority']:>3} {r['views']:>5} {r['slots']:>5} {r['downloads']:>9}  {r['schedule']}{flag}")
    total = sum(r["downloads"] for r in rows)
    q = settings.quota
    limit = q.daily_cap - q.safety_reserve
    print(f"\nTotal: {total} of {q.daily_cap} (scheduled limit {limit}, safety reserve {q.safety_reserve})")
    if total > limit:
        print(f"WARNING: plan exceeds the scheduled limit by {total - limit}; low-priority reports will be skipped.")
    return 0 if total <= limit else 1


def cmd_check(args) -> int:
    try:
        settings = load_settings(args.config)
        register = load_register(args.config)
    except ConfigError as e:
        print(e)
        return 1
    active = [r for r in register.reports if r.active]
    unverified = [r.id for r in active if not r.verified]
    print(f"settings.yaml OK. Data root: {settings.data_root_path}")
    print(f"reports.yaml OK: {len(register.reports)} reports, {len(active)} active.")
    if unverified:
        print(f"Active but not yet verified on the live site: {', '.join(unverified)}")
    return 0


def cmd_status(args) -> int:
    from .service import Service
    svc = Service(args.config)
    q = svc.quota.status()
    print(f"Status: {svc.status()}   allowance day {q.quota_day}: {q.used} used, {q.remaining} remaining of {q.cap}")
    for r in svc.jobs.recent(15):
        print(f"  {r['updated_at'][:19]}  {r['state']:11} {r['report_id']}/{r['view']}  {r['reason'] or r['last_error'] or ''}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="collector", description="GCIP Barchart Collector")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_DIR, help="folder with settings.yaml and reports.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start the collector")
    r.add_argument("--no-tray", action="store_true", help="do not show the tray icon")
    r.add_argument("--open-dashboard", action="store_true", help="open the dashboard in your browser")
    r.add_argument("--wait-lock", type=float, default=0, help="wait this many seconds for another collector to exit")
    sub.add_parser("login", help="log in to Barchart in the collector's browser profile")
    o = sub.add_parser("once", help="download one report now")
    o.add_argument("report")
    o.add_argument("--view")
    pl = sub.add_parser("plan", help="show projected downloads for a day")
    pl.add_argument("--date")
    sub.add_parser("check", help="validate configuration files")
    sub.add_parser("status", help="print quota and recent jobs")
    args = p.parse_args(argv)
    try:
        return {"run": cmd_run, "login": cmd_login, "once": cmd_once, "plan": cmd_plan,
                "check": cmd_check, "status": cmd_status}[args.cmd](args)
    except ConfigError as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
