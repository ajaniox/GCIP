"""Symbol lookup on the live site (runs on the worker's browser thread).

Barchart's overview page /stocks/quotes/{symbol}/overview works for every asset type
(it shows 'Name (SYMBOL)' in its heading, or a 'Site Map' page for unknown symbols),
and links the symbol's other pages under /{asset_path}/quotes/{symbol}/{page}. Those
links tell which reports exist for the symbol and for this subscription.
"""
from __future__ import annotations

import logging
import re
from typing import Optional
from urllib.parse import quote, unquote

from ..symbols import SymbolInfo, asset_type_of, candidates

log = logging.getLogger(__name__)
OVERVIEW = "https://www.barchart.com/stocks/quotes/{symbol}/overview"
HEADING_RE = re.compile(r"^(?P<name>.+?)\s*\((?P<symbol>[^()]+)\)\s*$")

LINKS_JS = r"""() => [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href'))"""


def parse_links(hrefs: list[str], symbol: str) -> tuple[Optional[str], list[str]]:
    """(asset_path, pages) from the overview's links to /{asset_path}/quotes/{symbol}/{page}."""
    sym = symbol.upper()
    paths: dict[str, int] = {}
    pages: set[str] = set()
    for h in hrefs:
        h = unquote((h or "").split("?")[0].split("#")[0])
        m = re.search(r"/([a-z-]+)/quotes/([^/]+)/(.+?)/?$", h)
        if not m or m.group(2).upper() != sym:
            continue
        paths[m.group(1)] = paths.get(m.group(1), 0) + 1
        pages.add(m.group(3))
    asset_path = max(paths, key=paths.get) if paths else None
    return asset_path, sorted(pages)


def lookup(page, query: str, timeout_ms: int = 45000) -> Optional[SymbolInfo]:
    """Resolve a symbol on Barchart. Returns None if no spelling of it exists."""
    for cand in candidates(query):
        page.goto(OVERVIEW.format(symbol=quote(cand, safe="$*")), wait_until="domcontentloaded", timeout=timeout_ms)
        try:
            page.wait_for_selector("h1", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(2500)
        heading = (page.evaluate("() => (document.querySelector('h1') || {}).innerText || ''") or "").strip()
        m = HEADING_RE.match(heading)
        if not m or heading.lower().startswith("site map"):
            log.info("symbol %s: not found as %s (%r)", query, cand, heading[:60])
            continue
        name, shown = m.group("name").strip(), m.group("symbol").strip().upper()
        # Keep a rolling futures spelling (ES*0) as typed; otherwise use Barchart's symbol.
        symbol = cand if "*" in cand else shown
        asset_path, pages = parse_links(page.evaluate(LINKS_JS), shown)
        if not pages and shown != cand:
            asset_path, pages = parse_links(page.evaluate(LINKS_JS), cand)
        asset_path = asset_path or "stocks"
        return SymbolInfo(symbol=symbol, name=name, asset_type=asset_type_of(symbol, asset_path),
                          asset_path=asset_path, pages=pages)
    return None
