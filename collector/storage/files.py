"""File layout: staging -> final (atomic) or quarantine.

    {data_root}/
      staging/                     temporary, never read by GCIP
      quarantine/YYYY-MM-DD/       failed validation + reason + screenshot
      final/{asset_class}/{report_id}/{view}/{YYYY-MM-DD}/
          {name from filename_pattern}.csv, e.g. Unusual_Options_Activity_Stocks_20261201_1400.csv
          the same name with .json (sidecar)

Published files are then copied to the optional extra destinations (OneDrive,
external drive) under the same relative path. A failed copy is returned to the
caller to be retried later; it never affects the published file.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

DEFAULT_PATTERN = "{symbol}_{name}_{view}_{date}_{time}"


def render_name(pattern: str, *, name: str, report_id: str, view: str, when: datetime,
                symbol: Optional[str] = None) -> str:
    """Fill a filename pattern. Empty tokens (no symbol, the 'main' view) are dropped
    together with the separator next to them."""
    from ..config import file_label_from
    values = {
        "symbol": re.sub(r"[^A-Za-z0-9.]+", "", (symbol or "").lstrip("$^")).upper(),
        "name": name,
        "report_id": report_id,
        "view": "" if view == "main" else file_label_from(view),
        "date": f"{when:%Y%m%d}",
        "time": f"{when:%H%M}",
        "seconds": f"{when:%S}",
    }
    out = re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), ""), pattern)
    out = re.sub(r"([_\-. ])[_\-. ]+", r"\1", out).strip("_-. ")  # collapse separators left by empty tokens
    return re.sub(r'[\\/:*?"<>|]+', "-", out) or report_id


class FileStore:
    def __init__(self, data_root: Path, pattern: str = DEFAULT_PATTERN, copy_dirs: Iterable = ()):
        self.root = Path(data_root)
        self.pattern = pattern
        self.copy_dirs = [Path(d) for d in copy_dirs if d]
        self.staging = self.root / "staging"
        self.final = self.root / "final"
        self.quarantine = self.root / "quarantine"
        for p in (self.staging, self.final, self.quarantine):
            p.mkdir(parents=True, exist_ok=True)

    # ---- naming -----------------------------------------------------------
    def base_name(self, report_id: str, view: str, downloaded_at: datetime,
                  name: Optional[str] = None, symbol: Optional[str] = None) -> str:
        from ..config import file_label_from
        return render_name(self.pattern, name=name or file_label_from(report_id), report_id=report_id,
                           view=view, when=downloaded_at, symbol=symbol)

    def final_dir(self, asset_class: str, report_id: str, view: str, downloaded_at: datetime,
                  symbol: Optional[str] = None) -> Path:
        """final/{asset_class}/{report_id}/{view}/{date}; symbol reports go to
        final/symbols/{SYMBOL}/{report_id}/{view}/{date}."""
        base = self.final / asset_class
        if symbol:
            base = base / (re.sub(r"[^A-Za-z0-9.]+", "", symbol.lstrip("$^")).upper() or "UNKNOWN")
        return base / report_id / view / f"{downloaded_at:%Y-%m-%d}"

    def staging_path(self, job_id: int, suggested_name: str) -> Path:
        """Staging name keeps Barchart's own file name after '__' so it can be recorded."""
        name = Path(suggested_name or "download.csv")
        ext = name.suffix.lower() or ".csv"
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name.stem)[:120] or "download"
        return self.staging / f"job{job_id}_{int(time.time())}__{safe}{ext}"

    @staticmethod
    def barchart_name(staged: Path) -> str:
        return staged.name.split("__", 1)[1] if "__" in staged.name else ""

    def staged_files_for_job(self, job_id: int) -> list[Path]:
        return sorted(self.staging.glob(f"job{job_id}_*"))

    # ---- publish ------------------------------------------------------------
    SIDECAR_SUFFIX = ".meta.json"
    KIND_EXT = {"csv": ".csv", "text": ".json", "png": ".png"}

    def publish(self, staged: Path, asset_class: str, report_id: str, view: str,
                downloaded_at: datetime, sidecar: dict, name: Optional[str] = None,
                symbol: Optional[str] = None) -> tuple[Path, Path]:
        """Publish one downloaded file (CSV) with its sidecar. Returns (file, sidecar)."""
        files, side = self.publish_capture({"csv": staged}, asset_class, report_id, view, downloaded_at,
                                           sidecar, name, symbol)
        return files["csv"], side

    def publish_capture(self, staged: dict, asset_class: str, report_id: str, view: str,
                        downloaded_at: datetime, sidecar: dict, name: Optional[str] = None,
                        symbol: Optional[str] = None) -> tuple[dict, Path]:
        """Move the staged files of one capture ({'csv': path, 'text': path, 'png': path})
        into their final folder under one base name, and write one sidecar
        ({base}.meta.json) that lists them. Never overwrites: a name collision gets a
        numeric suffix. Returns ({kind: final path}, sidecar path)."""
        target_dir = self.final_dir(asset_class, report_id, view, downloaded_at, symbol)
        target_dir.mkdir(parents=True, exist_ok=True)
        base0 = self.base_name(report_id, view, downloaded_at, name, symbol)

        def paths(base):
            out = {k: target_dir / f"{base}{(p.suffix or self.KIND_EXT[k]) if k == 'csv' else self.KIND_EXT[k]}"
                   for k, p in staged.items()}
            return out, target_dir / f"{base}{self.SIDECAR_SUFFIX}"

        base, n = base0, 1
        targets, side = paths(base)
        while side.exists() or any(t.exists() for t in targets.values()):
            base = f"{base0}_{n}"
            n += 1
            targets, side = paths(base)
        sidecar = {**sidecar, "file_name": next(iter(targets.values())).name,
                   "files": {k: t.name for k, t in targets.items()}}
        # Write the sidecar first (to a temp name), then move the data files, then
        # rename the sidecar. A watcher sees the data files only with their sidecar.
        tmp_side = side.with_name(side.name + ".tmp")
        tmp_side.write_text(json.dumps(sidecar, indent=2, default=str), encoding="utf-8")
        for kind, src in staged.items():
            os.replace(src, targets[kind])       # atomic on the same volume
        os.replace(tmp_side, side)
        return targets, side

    # ---- extra destinations ------------------------------------------------
    def copy_targets(self, published: Path) -> list[Path]:
        """Where a published file goes in each extra destination (same relative path)."""
        rel = Path(published).relative_to(self.final)
        return [d / rel for d in self.copy_dirs]

    @staticmethod
    def copy_one(source: Path, dest: Path) -> None:
        """Copy via a temporary name so a sync client never picks up a half-written file."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        shutil.copy2(source, tmp)
        os.replace(tmp, dest)

    def copy_out(self, *published: Path) -> list[tuple[Path, Path, str]]:
        """Copy published files to every extra destination. Returns the failures as
        (source, dest, error) so they can be retried; never raises."""
        failed = []
        for src in published:
            try:
                targets = self.copy_targets(src)
            except ValueError:
                continue
            for dest in targets:
                try:
                    self.copy_one(src, dest)
                except Exception as e:
                    failed.append((Path(src), dest, f"{type(e).__name__}: {e}"))
        return failed

    def quarantine_file(self, staged: Optional[Path], job_id: int, reason: str,
                        details: dict, screenshot: Optional[bytes] = None) -> Path:
        day_dir = self.quarantine / f"{datetime.now():%Y-%m-%d}"
        day_dir.mkdir(parents=True, exist_ok=True)
        stem = f"job{job_id}_{datetime.now():%H%M%S}"
        if staged is not None and staged.exists():
            shutil.move(str(staged), day_dir / f"{stem}{staged.suffix or '.bin'}")
        if screenshot:
            (day_dir / f"{stem}.png").write_bytes(screenshot)
        (day_dir / f"{stem}.reason.json").write_text(
            json.dumps({"reason": reason, **details}, indent=2, default=str), encoding="utf-8")
        return day_dir / stem

    # ---- housekeeping -------------------------------------------------------
    def clear_staging(self, keep: Optional[set[Path]] = None) -> int:
        keep = keep or set()
        n = 0
        for p in self.staging.iterdir():
            if p.is_file() and p not in keep:
                try:
                    p.unlink()
                    n += 1
                except OSError:
                    pass
        return n

    def prune_quarantine(self, retention_days: int) -> int:
        cutoff = datetime.now() - timedelta(days=retention_days)
        n = 0
        for d in self.quarantine.iterdir():
            try:
                day = datetime.strptime(d.name, "%Y-%m-%d")
            except ValueError:
                continue
            if day < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                n += 1
        return n
