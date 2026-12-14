"""Adapters for per-symbol pages (/{asset_path}/quotes/{symbol}/{page}) and for
reports configured entirely with steps (Add New Report, scope 8)."""
from __future__ import annotations

from .base import AdapterError, PageAdapter, ViewNotConfirmed


class SymbolPageAdapter(PageAdapter):
    """A symbol's sub-page. The report's params choose the expiration (rolling rule)
    and the strike range; the choice made is recorded in the file's sidecar."""
    page_type = "symbol_page"

    def url_for(self, view: str) -> str:
        return self.report.url

    def select_view(self, view: str) -> None:
        if view != "main":
            raise ViewNotConfirmed(f"symbol pages have only the main view, not {view!r}")
        p = self.report.params
        if p.get("expiration"):
            self.select_expiration(p["expiration"])
        if p.get("moneyness"):
            self.select_moneyness(p["moneyness"])

    def confirm_view(self, view: str) -> str:
        parts = []
        if self.chosen_expiration:
            exp = self.expirations() or {}
            if exp.get("current") not in (None, self.chosen_expiration) and \
                    f"expiration={self.chosen_expiration}" not in self.page.url:
                raise ViewNotConfirmed(f"page shows expiration {exp.get('current')!r}, "
                                       f"expected {self.chosen_expiration!r}")
            parts.append(f"expiration={self.chosen_expiration}")
        if self.chosen_moneyness:
            parts.append(f"moneyness={self.chosen_moneyness}")
        return "confirmed" + (": " + "; ".join(parts) if parts else "")


class StepsAdapter(PageAdapter):
    """A page set up only through configured steps: navigate, choose dropdowns,
    filters, expiration, wait. Collection (CSV / text / PNG) follows the steps."""
    page_type = "steps"

    def url_for(self, view: str) -> str:
        return self.report.url

    def select_view(self, view: str) -> None:
        if view != "main" and not self.report.view_params.get(view):
            raise ViewNotConfirmed(f"view {view!r} needs a view_params entry for a steps page")
        # A view of a steps page may be a dropdown value: view_params {technical: "select[name=viewName]=technical"}
        spec = self.report.view_params.get(view)
        if spec and "=" in spec:
            sel, value = spec.rsplit("=", 1)
            loc = self.page.locator(sel)
            if not loc.count():
                raise AdapterError(f"view selector {sel!r} not found")
            loc.first.select_option(value=value, timeout=8000)
            self.page.wait_for_timeout(int(self.s.settle_seconds * 1000))

    def confirm_view(self, view: str) -> str:
        spec = self.report.view_params.get(view)
        if spec and "=" in spec:
            sel, value = spec.rsplit("=", 1)
            current = self.page.locator(sel).first.input_value()
            if current != value:
                raise ViewNotConfirmed(f"{sel} shows {current!r}, expected {value!r}")
            return f"confirmed: {sel}={value}"
        return "steps"
