"""Notifications: event log, Windows toast, optional phone push and GCIP outbox."""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from .config import NotificationSettings
from .storage.db import Database

log = logging.getLogger(__name__)

LEVEL_LOG = {"info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR, "attention": logging.WARNING}


class Notifier:
    def __init__(self, db: Database, settings: NotificationSettings, outbox_root: Optional[Path] = None):
        self.db = db
        self.s = settings
        self.outbox = Path(settings.outbox_dir) if settings.outbox_dir else None
        if self.outbox and not self.outbox.is_absolute() and outbox_root:
            self.outbox = outbox_root / self.outbox
        self._last_sent: dict[str, float] = {}

    def event(self, level: str, component: str, message: str, job_id: Optional[int] = None,
              data: Optional[dict] = None) -> None:
        """Record an event (always) and log it."""
        log.log(LEVEL_LOG.get(level, logging.INFO), "[%s] %s", component, message)
        try:
            self.db.log_event(level, component, message, job_id, data)
        except Exception as e:  # never let logging break collection
            log.error("could not write event: %s", e)

    def alert(self, title: str, message: str, key: Optional[str] = None, min_interval_s: int = 600,
              level: str = "attention") -> None:
        """Record an event and push it to you. Alerts with the same key are rate-limited."""
        self.event(level, "notifier", f"{title}: {message}")
        k = key or title
        now = time.monotonic()
        if k in self._last_sent and now - self._last_sent[k] < min_interval_s:
            return
        self._last_sent[k] = now
        threading.Thread(target=self._deliver, args=(title, message, level), daemon=True).start()

    def _deliver(self, title: str, message: str, level: str) -> None:
        if self.s.windows_toast:
            self._toast(title, message)
        if self.s.webhook_url:
            try:
                import httpx
                httpx.post(self.s.webhook_url, content=message.encode("utf-8"),
                           headers={"Title": f"GCIP Collector: {title}", "Priority": "high" if level == "attention" else "default"},
                           timeout=10)
            except Exception as e:
                log.warning("webhook notification failed: %s", e)
        if self.outbox:
            try:
                self.outbox.mkdir(parents=True, exist_ok=True)
                name = f"barchart_collector_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
                (self.outbox / name).write_text(json.dumps({
                    "source": "barchart_collector", "time": datetime.now().isoformat(timespec="seconds"),
                    "level": level, "title": title, "message": message}, indent=2), encoding="utf-8")
            except Exception as e:
                log.warning("outbox notification failed: %s", e)

    @staticmethod
    def _toast(title: str, message: str) -> None:
        try:
            from win11toast import notify  # optional dependency
            notify(f"GCIP Collector: {title}", message)
            return
        except ImportError:
            pass
        except Exception as e:
            log.debug("win11toast failed: %s", e)
        # Fallback: PowerShell balloon tip (no extra packages needed)
        try:
            import subprocess
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                f"$n.ShowBalloonTip(10000,{_ps_quote('GCIP Collector: ' + title)},{_ps_quote(message)},'Warning');"
                "Start-Sleep -Seconds 11;$n.Dispose()"
            )
            subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            log.debug("toast fallback failed: %s", e)


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''")[:250] + "'"
