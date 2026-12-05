"""How the planning app plugs into the shell (see core/registry.py)."""
from core import registry
from core.registry import NavItem, Task

from . import roles as R

for key, name, default, unit, lo, hi, desc in [
    ("forecast_horizon_months", "Forecast horizon", 6, "months", 1, 24,
     "How many months ahead a new forecast looks."),
    ("coverage_months", "Purchase plan cover", 3, "months", 1, 12,
     "Months of demand a purchase plan covers after the vendor's lead time."),
    ("safety_stock_days", "Safety stock", 30, "days", 0, 180,
     "Extra days of average demand kept as a buffer in purchase plans."),
    ("mape_low_confidence_pct", "Low forecast confidence", 30, "%", 5, 100,
     "Forecasts whose back-tested error (MAPE) is above this are flagged as low confidence."),
]:
    registry.register_rule(key, name, default, unit, lo, hi, desc, module="planning")


def _to_decide(request):
    from .models import PurchasePlan
    return PurchasePlan.objects.for_company(request.company).filter(
        state=PurchasePlan.SUBMITTED).count()


registry.register_nav("purchase", "Purchase", "bi-bag", order=40, items=[
    NavItem("Sales history", "planning:history", roles=R.VIEW, order=50, group="reports"),
    NavItem("Demand forecasts", "planning:forecasts", roles=R.VIEW, order=51),
    NavItem("Forecast accuracy", "planning:accuracy", roles=R.VIEW, order=53, group="reports"),
    NavItem("Purchase plans", "planning:plans", roles=R.VIEW + R.DECIDE, badge=_to_decide,
            order=52),
])


@registry.register_tasks
def planning_tasks(request):
    from .models import PurchasePlan

    u, out = request.user, []
    qs = PurchasePlan.objects.for_company(request.company)
    if u.has_role(*R.DECIDE):
        n = qs.filter(state=PurchasePlan.SUBMITTED).count()
        out.append(Task(f"{n} purchase plan(s) to decide", n, "/planning/plans/?state=submitted",
                        "bi-clipboard-check"))
    if u.has_role(*R.EDIT):
        n = qs.filter(state=PurchasePlan.RETURNED).count()
        out.append(Task(f"{n} purchase plan(s) sent back", n, "/planning/plans/?state=returned",
                        "bi-arrow-return-left"))
        n = qs.filter(state=PurchasePlan.APPROVED).count()
        out.append(Task(f"{n} approved plan(s) to order", n, "/planning/plans/?state=approved",
                        "bi-cart-plus"))
    return out


def _seed(company, stdout):
    from .demo import seed
    seed(company, stdout)


registry.register_seed(_seed, order=58)
