from .base import AdapterError, NothingToCollect, PageAdapter, ViewNotConfirmed
from .calendar_tabs import CalendarTabsAdapter
from .screener_table import OptionsFlowAdapter, ScreenerTableAdapter
from .symbol_page import StepsAdapter, SymbolPageAdapter

ADAPTERS: dict[str, type[PageAdapter]] = {
    "screener_table": ScreenerTableAdapter,
    "options_flow": OptionsFlowAdapter,
    "single_view": OptionsFlowAdapter,   # pages without a view selector
    "calendar_tabs": CalendarTabsAdapter,  # earnings & dividends calendar: tab + date card
    "symbol_page": SymbolPageAdapter,     # /{asset_path}/quotes/{symbol}/{page}
    "steps": StepsAdapter,                # configured with steps only (Add New Report)
}


def adapter_for(page_type: str) -> type[PageAdapter]:
    try:
        return ADAPTERS[page_type]
    except KeyError:
        raise AdapterError(f"no adapter for page_type {page_type!r}; known: {sorted(ADAPTERS)}")


__all__ = ["ADAPTERS", "AdapterError", "NothingToCollect", "PageAdapter", "ViewNotConfirmed", "adapter_for"]
