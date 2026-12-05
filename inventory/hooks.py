"""How the inventory app plugs into the shell (see core/registry.py)."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from core import registry
from core.registry import NavItem, ReminderSpec, SearchResult, Task

from . import roles as R

# ---------------------------------------------------------------------------
# Business rules
# ---------------------------------------------------------------------------
for key, name, default, unit, lo, hi, desc in [
    ("near_expiry_days", "Near-expiry alert window", 180, "days", 7, 730,
     "Lots with this many days or fewer to expiry are flagged near expiry, and Inventory and "
     "Sales are alerted."),
    ("near_expiry_escalation_days", "Near-expiry escalation", 14, "days", 1, 90,
     "A near-expiry lot with no action (offer, write-off) for this long is escalated to the "
     "General Manager."),
    ("min_sellable_days", "Minimum sellable shelf life (default)", 30, "days", 0, 730,
     "Lots with less shelf life left are not reserved for sales. A product's own minimum "
     "shelf life at sale overrides this."),
    ("min_receipt_shelf_life_pct", "Minimum shelf life at receipt (default)", 60, "%", 0, 100,
     "QA is warned when a received lot has less than this % of the product's typical shelf "
     "life left. A product's own minimum on receipt overrides this."),
    ("count_tolerance_pct", "Count variance tolerance", 2, "%", 0, 50,
     "Count variances within this % of the system quantity are adjusted automatically; larger "
     "ones need a reason or a recount."),
    ("count_approval_value", "Count adjustment approval threshold", 10000, "company currency",
     0, 10000000, "Adjustments at or above this value need General Manager approval."),
    ("scrap_value_notify_management", "Write-off value that alerts management", 50000,
     "company currency", 0, 100000000,
     "Write-off requests at or above this value are also reported to Executive Management."),
]:
    registry.register_rule(key, name, default, unit, lo, hi, desc, module="inventory")


# ---------------------------------------------------------------------------
# Menu
# ---------------------------------------------------------------------------
def _qa_waiting(request):
    from .models import QualityCheck
    return QualityCheck.objects.for_company(request.company).filter(
        state=QualityCheck.PENDING).count()


def _approvals(request):
    from .models import Scrap, StockCountLine
    n = 0
    if request.user.has_role("gm"):
        n += StockCountLine.objects.filter(count__company=request.company,
                                           state=StockCountLine.AWAITING).count()
    if request.user.has_role("gm", "qa"):
        n += Scrap.objects.for_company(request.company).filter(state=Scrap.PENDING).count()
    return n


registry.register_nav("inventory", "Inventory", "bi-box-seam", order=50, items=[
    NavItem("Overview", "inventory:overview", roles=R.VIEW, order=0),
    NavItem("Receipts", "inventory:receipts", roles=R.VIEW, order=10),
    NavItem("Deliveries", "inventory:deliveries", roles=R.VIEW, order=11),
    NavItem("Internal transfers", "inventory:internal", roles=R.VIEW, order=12),
    NavItem("Returns", "inventory:returns", roles=R.VIEW, order=13),
    NavItem("Quality checks", "inventory:quality", roles=R.VIEW, badge=_qa_waiting, order=20),
    NavItem("Stock", "inventory:stock", roles=R.VIEW, order=30, group="reports"),
    NavItem("Lots", "inventory:lots", roles=R.VIEW, order=31, group="reports"),
    NavItem("Expiry", "inventory:expiry", roles=R.VIEW, order=32, group="reports"),
    NavItem("Moves history", "inventory:moves", roles=R.VIEW, order=33, group="reports"),
    NavItem("Counts", "inventory:counts", roles=R.COUNT, order=40),
    NavItem("Write-offs", "inventory:scraps", roles=R.VIEW, order=41),
    NavItem("Approvals", "inventory:approvals", roles=R.APPROVE, badge=_approvals, order=42),
    NavItem("Recalls", "inventory:recalls", roles=R.VIEW, order=43),
    NavItem("Valuation", "inventory:valuation", roles=R.VALUATION, order=50, group="reports"),
    NavItem("Landed costs", "inventory:landed_costs", roles=R.LANDED, order=51),
    NavItem("Stock ageing", "inventory:ageing", roles=R.VIEW, order=52, group="reports"),
    NavItem("Warehouses", "inventory:warehouses", roles=R.VIEW, order=60, group="config"),
    NavItem("Locations", "inventory:locations", roles=R.VIEW, order=61, group="config"),
])


# ---------------------------------------------------------------------------
# Search, tasks, reminders, daily job, demo data
# ---------------------------------------------------------------------------
@registry.register_search
def search_inventory(request, q):
    from .models import Lot, Picking

    if not request.user.has_role(*R.VIEW):
        return []
    out = [SearchResult("Lots", f"{lt.name} – {lt.product.name}", lt.get_absolute_url(),
                        f"Expiry {lt.expiry_date:%d %b %Y}" if lt.expiry_date else "")
           for lt in Lot.objects.for_company(request.company).filter(
               name__icontains=q).select_related("product")[:15]]
    out += [SearchResult("Transfers", p.name, p.get_absolute_url(),
                         f"{p.get_kind_display()} · {p.get_state_display()}")
            for p in Picking.objects.for_company(request.company).filter(
                Q(name__icontains=q) | Q(origin__icontains=q))[:15]]
    return out


@registry.register_tasks
def inventory_tasks(request):
    from .models import Picking, QualityCheck, Scrap, StockCount, StockCountLine

    u, c, out = request.user, request.company, []
    if u.has_role("warehouse", "inventory"):
        n = Picking.objects.for_company(c).filter(
            state=Picking.READY, kind__in=[Picking.DELIVERY, Picking.RETURN_OUT,
                                           Picking.INTERNAL]).count()
        out.append(Task(f"{n} transfer(s) ready to ship or move", n, "/inventory/deliveries/",
                        "bi-truck"))
        n = Picking.objects.for_company(c).filter(
            kind__in=[Picking.RECEIPT, Picking.RETURN_IN],
            state__in=[Picking.READY, Picking.WAITING]).count()
        out.append(Task(f"{n} receipt(s) to receive", n, "/inventory/receipts/",
                        "bi-box-arrow-in-down"))
    if u.has_role("qa"):
        n = QualityCheck.objects.for_company(c).filter(state=QualityCheck.PENDING).count()
        out.append(Task(f"{n} lot(s) in quarantine to inspect", n, "/inventory/quality/",
                        "bi-clipboard-check"))
    if u.has_role("warehouse", "inventory"):
        n = StockCount.objects.for_company(c).filter(
            assigned_to=u, state=StockCount.IN_PROGRESS).count()
        out.append(Task(f"{n} stock count(s) to do", n, "/inventory/counts/", "bi-list-ol"))
    if u.has_role("inventory"):
        n = StockCount.objects.for_company(c).filter(state=StockCount.SUBMITTED).count()
        out.append(Task(f"{n} count(s) to reconcile", n, "/inventory/counts/", "bi-sliders"))
    if u.has_role("gm"):
        n = StockCountLine.objects.filter(count__company=c,
                                          state=StockCountLine.AWAITING).count()
        out.append(Task(f"{n} stock adjustment(s) to approve", n, "/inventory/approvals/",
                        "bi-check2-square"))
    if u.has_role("gm", "qa"):
        n = Scrap.objects.for_company(c).filter(state=Scrap.PENDING).count()
        out.append(Task(f"{n} write-off(s) to approve", n, "/inventory/approvals/",
                        "bi-trash"))
    return out


@registry.register_daily_job
def expiry_scan(company):
    from .services import run_expiry_scan
    run_expiry_scan(company)


@registry.register_reminders
def inventory_reminders(company):
    from core.rules import rule_int

    from .models import Lot, Quant, QualityCheck, StockCount
    from .services import lots_in_stock, projected_unsold

    out = []
    today = timezone.localdate()
    esc = rule_int("near_expiry_escalation_days", company)
    stale = lots_in_stock(company).filter(
        near_expiry_since__isnull=False, last_action_at__lte=today - timedelta(days=esc // 2),
        hold=Lot.OK).select_related("product")
    for lot in stale[:20]:
        left = projected_unsold(lot)
        if left <= 0:
            continue
        out.append(ReminderSpec(
            key=f"near-expiry-{lot.pk}", kind="near-expiry", roles=["sales", "sales_manager",
                                                                    "inventory"],
            title=f"Offer {lot.product.name} lot {lot} before it expires",
            explain=f"Lot {lot} expires on {lot.expiry_date:%d %b %Y} ({lot.days_to_expiry} "
                    f"days). At the current sales rate about {left:g} units will be left "
                    f"unsold.",
            impact="Unsold stock is written off at cost and lowers margin.",
            recommendation="Offer the lot to existing customers who buy this product, or "
                           "request a write-off if nobody will take it.",
            basis="Average monthly sales over 12 months, earlier-expiring lots sold first, "
                  "and the minimum sellable shelf life.",
            url=lot.get_absolute_url(), action_label="Open lot",
            priority="high" if lot.days_to_expiry < 90 else "medium"))
    old_qc = QualityCheck.objects.for_company(company).filter(
        state=QualityCheck.PENDING, created_at__date__lte=today - timedelta(days=2)).count()
    if old_qc:
        out.append(ReminderSpec(
            key="qa-backlog", kind="quality", roles=["qa"],
            title=f"{old_qc} lot(s) have waited in quarantine for more than 2 days",
            explain=f"{old_qc} received or returned lot(s) are still waiting for inspection.",
            impact="Stock in quarantine cannot be sold, so orders may wait.",
            recommendation="Inspect the oldest lots first and release or reject them.",
            basis="Quality checks still pending two days after the goods arrived.",
            url="/inventory/quality/", action_label="Open quality checks"))
    last = StockCount.objects.for_company(company).filter(state=StockCount.CLOSED).order_by(
        "-closed_at").first()
    has_stock = Quant.objects.filter(company=company, quantity__gt=0).exists()
    if has_stock and (last is None or (today - timezone.localdate(last.closed_at)).days > 90):
        out.append(ReminderSpec(
            key="count-due", kind="count", roles=["inventory"],
            title="A cycle count is due",
            explain="No stock count has been closed in the last 90 days." if last else
                    "No stock count has been done yet.",
            impact="Undetected differences distort stock value, FEFO picking and planning.",
            recommendation="Schedule a cycle count, starting with cold-chain and high-value "
                           "stock.",
            basis="Date of the last closed count.", url="/inventory/counts/new/",
            action_label="Schedule a count"))
    return out


def _seed(company, stdout):
    from .demo import seed
    seed(company, stdout)


registry.register_seed(_seed, order=50)
