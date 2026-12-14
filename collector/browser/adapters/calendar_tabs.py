"""Adapter for Barchart's Earnings & Dividends calendar (/stocks/earnings-dividends).

The page shows one list at a time: a tab (Earnings / Dividends) and one date card
from a strip of upcoming dates. Neither is selectable by URL, so both are clicked.

Views are configured in reports.yaml through `view_params`, as "<tab>:<n>", where n
is the position of the date card (1 = first date shown):

    views: [day1, day2, day3, day4, day5]
    view_params: {day1: "dividends:1", day2: "dividends:2", ...}

Every download is the list for one tab and one date.
"""
from __future__ import annotations

import re
from typing import Optional

from .base import AdapterError, PageAdapter, ViewNotConfirmed

DATE_CARDS = "li.date-item"


def parse_param(param: str) -> tuple[str, int]:
    m = re.fullmatch(r"(earnings|dividends):(\d+)", (param or "").strip().lower())
    if not m or int(m.group(2)) < 1:
        raise AdapterError(f"calendar view parameter must look like 'dividends:1', got {param!r}")
    return m.group(1), int(m.group(2))


class CalendarTabsAdapter(PageAdapter):
    page_type = "calendar_tabs"

    def url_for(self, view: str) -> str:
        return self.report.url

    def _card(self, n: int):
        cards = self.page.locator(DATE_CARDS)
        count = cards.count()
        if count < n:
            raise ViewNotConfirmed(f"the page shows only {count} date(s); date #{n} is not available")
        return cards.nth(n - 1)

    def select_view(self, view: str) -> None:
        tab, n = parse_param(self.report.view_param(view))
        link = self._card(n).locator(f"a[data-ng-click*=\"'{tab}'\"]").first
        try:
            # The card's own link selects the date and the tab together.
            link.click(timeout=8000)
        except Exception as e:
            raise AdapterError(f"could not open {tab} for date #{n}: {e}")
        self.page.wait_for_timeout(int(self.s.settle_seconds * 1000))
        self.wait_for_table()

    def _state(self) -> dict:
        return self.page.evaluate(r"""(sel) => {
            const cards = [...document.querySelectorAll(sel)];
            const active = cards.findIndex(c => c.classList.contains('active'));
            const tab = [...document.querySelectorAll("[data-ng-click^='changeTab']")]
                .find(a => a.classList.contains('active') || (a.parentElement && a.parentElement.classList.contains('active')));
            const typeLink = active >= 0 ? cards[active].querySelector('a.active') : null;
            return {index: active + 1,
                    date: active >= 0 ? cards[active].innerText.split('\n').slice(0, 2).join(' ').trim() : null,
                    tab: tab ? tab.textContent.trim().toLowerCase() : null,
                    cardType: typeLink ? typeLink.textContent.trim().toLowerCase() : null};
        }""", DATE_CARDS)

    def confirm_view(self, view: str) -> str:
        tab, n = parse_param(self.report.view_param(view))
        st = self._state()
        shown = st.get("tab") or st.get("cardType") or ""
        if st["index"] != n or not shown.startswith(tab):
            raise ViewNotConfirmed(f"page shows {shown or 'unknown'} for date #{st['index']}, expected {tab} for date #{n}")
        return f"confirmed: {tab} {st['date']}"

    def current_view_value(self) -> Optional[str]:   # not used for this page
        return None
