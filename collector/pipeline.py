"""File pipeline: validate -> schema checks -> publish + catalog, or quarantine."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import __version__
from .config import Report, Settings
from .storage.db import Database, utcnow_iso
from .storage.files import FileStore
from .storage.validate import ValidationResult, validate_csv


@dataclass
class PipelineResult:
    ok: bool
    reason: str = ""
    file_path: Optional[Path] = None
    sidecar_path: Optional[Path] = None
    schema_changed: bool = False
    identical_to_previous: bool = False
    validation: Optional[ValidationResult] = None
    row_count: int = 0
    files: Optional[dict] = None


class FilePipeline:
    def __init__(self, db: Database, files: FileStore, settings: Settings):
        self.db = db
        self.files = files
        self.s = settings

    # ---- schema bookkeeping ------------------------------------------------
    def known_signatures(self, report_id: str, view: str) -> set[str]:
        rows = self.db.query("SELECT signature FROM schemas WHERE report_id=? AND view=? AND accepted=1",
                             (report_id, view))
        return {r["signature"] for r in rows}

    def other_view_with_signature(self, report_id: str, view: str, signature: str) -> Optional[str]:
        row = self.db.one("SELECT view FROM schemas WHERE report_id=? AND view<>? AND signature=? AND accepted=1",
                          (report_id, view, signature))
        return row["view"] if row else None

    def remember_schema(self, report_id: str, view: str, v: ValidationResult) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO schemas(report_id, view, signature, columns, first_seen, accepted) VALUES(?,?,?,?,?,1)",
            (report_id, view, v.schema_signature, json.dumps(v.columns), utcnow_iso()))

    def previous_hash(self, report_id: str, view: str) -> Optional[str]:
        row = self.db.one("SELECT sha256 FROM catalog WHERE report_id=? AND view=? ORDER BY downloaded_at DESC, id DESC LIMIT 1",
                          (report_id, view))
        return row["sha256"] if row else None

    # ---- extra destinations (OneDrive / external) ------------------------------
    def queue_copy(self, src: Path, dest: Path, error: str) -> None:
        self.db.execute(
            "INSERT INTO copy_pending(source, dest, attempts, last_error, created_at) VALUES(?,?,1,?,?) "
            "ON CONFLICT(dest) DO UPDATE SET attempts=attempts+1, last_error=excluded.last_error",
            (str(src), str(dest), error[:500], utcnow_iso()))

    def retry_copies(self, limit: int = 200) -> tuple[int, int]:
        """Retry failed copies. Returns (copied, still_failing)."""
        ok = bad = 0
        for row in self.db.query("SELECT * FROM copy_pending ORDER BY id LIMIT ?", (limit,)):
            src, dest = Path(row["source"]), Path(row["dest"])
            if not src.exists():          # source gone (deleted by hand): nothing to copy
                self.db.execute("DELETE FROM copy_pending WHERE id=?", (row["id"],))
                continue
            try:
                self.files.copy_one(src, dest)
            except Exception as e:
                self.db.execute("UPDATE copy_pending SET attempts=attempts+1, last_error=? WHERE id=?",
                                (f"{type(e).__name__}: {e}"[:500], row["id"]))
                bad += 1
                continue
            self.db.execute("DELETE FROM copy_pending WHERE id=?", (row["id"],))
            ok += 1
        return ok, bad

    # ---- main entry ----------------------------------------------------------
    MIN_PNG_BYTES = 2000

    def validate_extra(self, kind: str, path: Path) -> tuple[bool, str, int]:
        """(ok, reason, rows) for a text capture (JSON) or a screenshot (PNG)."""
        try:
            data = path.read_bytes()
        except OSError as e:
            return False, f"{kind} capture missing: {e}", 0
        if kind == "png":
            if not data.startswith(b"\x89PNG"):
                return False, "screenshot is not a PNG image", 0
            if len(data) < self.MIN_PNG_BYTES:
                return False, f"screenshot is almost empty ({len(data)} bytes)", 0
            return True, "", 0
        try:
            doc = json.loads(data.decode("utf-8"))
        except Exception as e:
            return False, f"text capture is not valid JSON: {e}", 0
        rows = sum(len(s.get("rows") or []) for s in doc.get("sections", []))
        text = sum(len(s.get("text") or "") for s in doc.get("sections", []))
        if not rows and not text:
            return False, "text capture found no rows or text on the page", 0
        return True, "", rows

    def process(self, job, report: Report, staged: Optional[Path], downloaded_at: datetime,
                view_status: str = "unknown", screenshot: Optional[bytes] = None,
                extras: Optional[dict] = None, capture_info: Optional[dict] = None) -> PipelineResult:
        """Validate and publish one capture: the downloaded CSV (if any) plus text (JSON)
        and screenshot (PNG) captures. Anything invalid sends the whole capture to quarantine."""
        vs = self.s.validation
        extras = {k: v for k, v in (extras or {}).items() if v is not None}
        details = {"job_id": job["id"], "report_id": report.id, "view": job["view"],
                   "slot_time": job["slot_time"], "url": report.url}

        def quarantine(reason, more=None, result_kw=None):
            first = staged if staged is not None else next(iter(extras.values()), None)
            for k, pth in extras.items():
                if pth is not first:
                    self.files.quarantine_file(pth, job["id"], f"{reason} ({k} file kept)", details, None)
            self.files.quarantine_file(first, job["id"], reason, {**details, **(more or {})}, screenshot)
            return PipelineResult(False, reason, **(result_kw or {}))

        v = None
        schema_changed = identical = False
        if staged is not None:
            min_rows = report.expected_min_rows if report.expected_min_rows is not None else vs.min_rows
            v = validate_csv(staged, vs.min_bytes, min_rows)
            if not v.ok:
                return quarantine(v.reason, result_kw={"validation": v})
            # Wrong-view protection: different views of a report have different columns.
            other = None
            if not report.views_share_columns:
                other = self.other_view_with_signature(report.id, job["view"], v.schema_signature)
            if other:
                reason = (f"columns are identical to the '{other}' view; the '{job['view']}' view was probably "
                          f"not applied on the page")
                return quarantine(reason, {"columns": v.columns}, {"validation": v})
            known = self.known_signatures(report.id, job["view"])
            schema_changed = bool(known) and v.schema_signature not in known
            if schema_changed and vs.on_schema_change == "quarantine":
                return quarantine("column layout changed (schema drift); quarantined by settings",
                                  {"columns": v.columns}, {"schema_changed": True, "validation": v})
            self.remember_schema(report.id, job["view"], v)
            prev = self.previous_hash(report.id, job["view"])
            identical = prev is not None and prev == v.sha256

        text_rows = 0
        for kind, pth in extras.items():
            ok, reason, rows = self.validate_extra(kind, pth)
            if not ok:
                return quarantine(reason, result_kw={"validation": v})
            text_rows += rows
        if staged is None and not extras:
            return quarantine("nothing was collected")

        staged_all = ({"csv": staged} if staged is not None else {}) | extras
        file_info = {}
        for kind, pth in staged_all.items():
            data = pth.read_bytes()
            file_info[kind] = {"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        sidecar = {
            "report_id": report.id,
            "report_name": report.name,
            "symbol": report.symbol,
            "template": report.template,
            "asset_class": report.asset_class,
            "view": job["view"],
            "view_check": view_status,
            "params": report.params or None,
            "methods": list(staged_all),
            "slot_time": job["slot_time"],
            "downloaded_at": downloaded_at.isoformat(timespec="seconds"),
            "timezone": self.s.timezone,
            "source_url": report.url,
            "status": "SUCCESS",
            "file_details": file_info,
            "job_id": job["id"],
            "attempt": job["attempts"],
            "manual": bool(job["manual"]),
            "collector_version": __version__,
        }
        if capture_info:
            sidecar["capture"] = capture_info
        if v is not None:
            sidecar.update({
                "barchart_file_name": self.files.barchart_name(staged),
                "file_size_bytes": v.size_bytes, "row_count": v.row_count, "columns": v.columns,
                "sha256": v.sha256, "schema_signature": v.schema_signature, "schema_changed": schema_changed,
                "identical_to_previous": identical, "barchart_footer": v.footer})
        targets, side = self.files.publish_capture(staged_all, report.asset_class, report.id, job["view"],
                                                   downloaded_at, sidecar, name=report.label, symbol=report.symbol)
        # Sidecar first, so a watcher on the copy sees the data files only once their sidecar is there.
        for src, dest, err in self.files.copy_out(side, *targets.values()):
            self.queue_copy(src, dest, err)
        primary_kind = next(iter(targets))
        primary = targets[primary_kind]
        row_count = v.row_count if v is not None else text_rows
        self.db.execute(
            "INSERT INTO catalog(job_id, report_id, report_name, asset_class, view, slot_time, downloaded_at, file_path, "
            "sidecar_path, file_size_bytes, row_count, sha256, schema_signature, identical_to_previous, schema_changed, "
            "source_url, symbol, files, methods) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job["id"], report.id, report.name, report.asset_class, job["view"], job["slot_time"],
             downloaded_at.isoformat(timespec="seconds"), str(primary), str(side),
             file_info[primary_kind]["size_bytes"], row_count, file_info[primary_kind]["sha256"],
             v.schema_signature if v else None, int(identical), int(schema_changed), report.url, report.symbol,
             json.dumps({k: str(pth) for k, pth in targets.items()}), json.dumps(list(targets))))
        return PipelineResult(True, file_path=primary, sidecar_path=side, schema_changed=schema_changed,
                              identical_to_previous=identical, validation=v, row_count=row_count,
                              files=dict(targets))
