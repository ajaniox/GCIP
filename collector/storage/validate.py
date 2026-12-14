"""Validation of downloaded files before they are published."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

FOOTER_RE = re.compile(r'^\s*"?downloaded from barchart', re.IGNORECASE)
HTML_MARKERS = (b"<!doctype", b"<html", b"<head", b"<body", b"<?xml")


@dataclass
class ValidationResult:
    ok: bool
    reason: str = ""
    size_bytes: int = 0
    row_count: int = 0
    columns: list[str] = field(default_factory=list)
    schema_signature: str = ""
    sha256: str = ""
    footer: Optional[str] = None
    encoding: str = ""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def schema_signature(columns: list[str]) -> str:
    norm = "|".join(c.strip().lower() for c in columns)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _decode(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("unknown", raw, 0, 1, "cannot decode")


def validate_csv(path: Path, min_bytes: int = 100, min_rows: int = 1) -> ValidationResult:
    path = Path(path)
    if not path.exists():
        return ValidationResult(False, "file does not exist")
    size = path.stat().st_size
    res = ValidationResult(False, size_bytes=size)
    if size < min_bytes:
        res.reason = f"file too small ({size} bytes, minimum {min_bytes})"
        return res

    raw = path.read_bytes()
    head = raw[:512].lstrip().lower()
    if any(head.startswith(m) for m in HTML_MARKERS) or b"<html" in raw[:2048].lower():
        res.reason = "file is an HTML page, not CSV (often a login or error page)"
        return res
    if b"\x00" in raw[:4096]:
        res.reason = "file contains binary data"
        return res

    try:
        text, enc = _decode(raw)
    except UnicodeDecodeError:
        res.reason = "file cannot be decoded as text"
        return res
    res.encoding = enc

    lines = text.splitlines()
    # Barchart appends a "Downloaded from Barchart.com as of ..." footer line.
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and FOOTER_RE.match(lines[-1]):
        res.footer = lines.pop().strip().strip('"')
    try:
        rows = list(csv.reader(io.StringIO("\n".join(lines))))
    except csv.Error as e:
        res.reason = f"CSV parse error: {e}"
        return res
    rows = [r for r in rows if any(cell.strip() for cell in r)]
    if not rows:
        res.reason = "CSV has no header"
        return res

    header = [c.strip() for c in rows[0]]
    if len(header) < 2 or sum(1 for c in header if c) < 2:
        res.reason = f"CSV header looks wrong: {header[:5]}"
        return res
    data = rows[1:]
    width = len(header)
    ragged = sum(1 for r in data if len(r) != width)
    if data and ragged > max(2, len(data) // 10):
        res.reason = f"{ragged} of {len(data)} rows do not match the header width (truncated or corrupt)"
        return res
    if len(data) < min_rows:
        res.reason = f"only {len(data)} data rows (minimum {min_rows})"
        return res

    res.ok = True
    res.row_count = len(data)
    res.columns = header
    res.schema_signature = schema_signature(header)
    res.sha256 = sha256_file(path)
    return res
