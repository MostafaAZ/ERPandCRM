"""How the reporting app plugs into the shell (see core/registry.py)."""
from core import registry
from core.registry import NavItem, ReminderSpec

from . import roles as R

registry.register_nav("reporting", "Reporting", "bi-graph-up-arrow", order=80, items=[
    NavItem("Executive briefing", "reporting:executive", roles=R.EXECUTIVE, order=10),
    NavItem("Stock health", "reporting:stock", roles=R.STOCK, order=20),
    NavItem("Write-offs and recovery", "reporting:writeoffs", roles=R.WRITE_OFFS, order=30),
    NavItem("Financial reports", "accounting:reports", roles=("admin", "management", "gm"),
            order=40),
    NavItem("Forecast accuracy", "planning:accuracy", roles=("management", "gm"), order=50),
])


@registry.register_reminders
def reporting_reminders(company):
    """Management reminder when projected unsold stock is material."""
    from decimal import Decimal

    from . import services as S

    var = S.value_at_risk(company)
    unsold = sum((r["unsold_value"] for r in var), Decimal(0))
    stock = S.stock_value_total(company)
    if not unsold or not stock or unsold * 100 / stock < 1:
        return []
    cur = company.currency.code
    worst = max(var, key=lambda r: r["unsold_value"])
    return [ReminderSpec(
        key="reporting-unsold", kind="reporting", roles=["management", "gm"],
        title=f"{unsold:,.0f} {cur} of stock is projected to be left unsold at expiry",
        explain=f"At the current sales rate, {len([r for r in var if r['unsold_value']])} "
                f"lot(s) will not sell before expiry; the largest is {worst['product'].name} "
                f"lot {worst['lot'].name}.",
        impact="Unsold stock at expiry becomes write-off value and lowers the margin.",
        recommendation="Ask sales to offer these lots to existing customers now, and hold "
                       "new purchases of the same products.",
        basis="Value at risk by lot: projected unsold at the 12-month sales rate, earliest "
              "expiry first.", url="/reporting/stock/", action_label="Open stock health",
        priority="high")]


def _seed(company, stdout):
    from .demo import seed
    seed(company, stdout)


registry.register_seed(_seed, order=97)
