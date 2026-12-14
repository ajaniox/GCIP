"""Optional system-tray icon (requires `pystray` and `Pillow`; skipped if missing)."""
from __future__ import annotations

import logging
import threading
import webbrowser

log = logging.getLogger(__name__)

COLOURS = {"running": (47, 125, 79), "paused": (123, 135, 148), "needs_attention": (183, 121, 31), "stopped": (184, 58, 58)}


class _NoTray:
    def stop(self) -> None:
        pass


def start_tray(svc, dashboard_url: str):
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        log.info("tray icon disabled (install pystray and Pillow to enable it)")
        return _NoTray()

    def image(status: str):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((6, 6, 58, 58), fill=COLOURS.get(status, COLOURS["stopped"]) + (255,))
        return img

    icon = pystray.Icon(
        "gcip_collector", image("running"), "GCIP Barchart Collector",
        menu=pystray.Menu(
            pystray.MenuItem("Open dashboard", lambda: webbrowser.open(dashboard_url), default=True),
            pystray.MenuItem("Pause", lambda: svc.pause("paused from tray")),
            pystray.MenuItem("Resume", lambda: svc.resume()),
            pystray.MenuItem("Stop collector", lambda: svc.stop()),
        ))

    def updater():
        last = None
        while not svc.stop_event.wait(5):
            st = svc.status()
            if st != last:
                icon.icon = image(st)
                icon.title = f"GCIP Barchart Collector: {st.replace('_', ' ')}"
                last = st
        icon.stop()

    threading.Thread(target=icon.run, name="tray", daemon=True).start()
    threading.Thread(target=updater, name="tray-status", daemon=True).start()
    return icon
