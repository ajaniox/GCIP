"""Adapter for Barchart's standard screener / data-table pages.

Most Barchart list pages (options UOA, volume leaders, highs/lows, earnings,
IV rankings, ...) share the same data grid, view dropdown and download button.
"""
from __future__ import annotations

from .base import PageAdapter


class ScreenerTableAdapter(PageAdapter):
    page_type = "screener_table"


class OptionsFlowAdapter(PageAdapter):
    """Options flow and unusual-activity pages have a single view (no view selector)."""
    page_type = "options_flow"

    def url_for(self, view: str) -> str:
        return self.report.url
