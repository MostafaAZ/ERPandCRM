"""How the sales app plugs into the shell (see core/registry.py)."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from core import registry
from core.registry import NavItem, ReminderSpec, SearchResult, Task

from . import roles as R

for key, name, default, unit, lo, hi, desc in [
    ("sales_discount_approval_pct", "Discount needing approval", 10, "%", 0, 100,
     "Lines priced more than this below the price list need a sales manager's approval."),
    ("quotation_validity_days", "Quotation validity", 30, "days", 1, 365,
     "How long a new quotation is valid."),
    ("overdue_grace_days", "Overdue grace period", 0, "days", 0, 90,
     "Days after the due date before an invoice counts as overdue in sales warnings."),
]:
    registry.register_rule(key, name, default, unit, lo, hi, desc, module="sales")


def _connect():
    from accounting.models import Invoice
    from accounting.signals import invoice_changed
    from inventory.models import Picking
    from inventory.signals import picking_done

    from .services import on_invoice_changed, on_picking_done
    picking_done.connect(on_picking_done, sender=Picking, dispatch_uid="sales-picking-done")
    invoice_changed.connect(on_invoice_changed, sender=Invoice,
                            dispatch_uid="sales-invoice-changed")


_connect()


def _to_approve(request):
    from .models import SaleOrder
    from .services import can_approve
    return sum(1 for so in SaleOrder.objects.for_company(request.company).filter(
        state=SaleOrder.TO_APPROVE) if can_approve(request.user, so))


registry.register_nav("sales", "Sales", "bi-cart3", order=30, items=[
    NavItem("Quotations", "sales:quotations", roles=R.VIEW, order=10),
    NavItem("Sales orders", "sales:orders", roles=R.VIEW, order=11),
    NavItem("To approve", "sales:to_approve", roles=R.APPROVE, badge=_to_approve, order=12),
    NavItem("To invoice", "sales:to_invoice", roles=R.INVOICE, order=13),
    NavItem("Price lists", "sales:pricelists", roles=R.VIEW, order=20, group="config"),
    NavItem("Customer terms", "sales:terms", roles=R.TERMS, order=21, group="config"),
    NavItem("Sales analysis", "sales:analysis", roles=R.ANALYSIS, order=30, group="reports"),
])


@registry.register_search
def search_sales(request, q):
    from .views import visible_orders

    if not request.user.has_role(*R.VIEW):
        return []
    return [SearchResult("Sales orders", f"{so} – {so.customer}", so.get_absolute_url(),
                         so.get_state_display())
            for so in visible_orders(request).filter(
                Q(name__icontains=q) | Q(customer__name__icontains=q) |
                Q(client_order_ref__icontains=q)).select_related("customer")[:15]]


@registry.register_tasks
def sales_tasks(request):
    from .models import SaleOrder
    from .views import visible_orders

    u, out = request.user, []
    if u.has_role(*R.APPROVE):
        n = _to_approve(request)
        out.append(Task(f"{n} sales order(s) to approve", n, "/sales/to-approve/",
                        "bi-check2-square"))
    if u.has_role(*R.EDIT):
        n = visible_orders(request).filter(state__in=[SaleOrder.DRAFT, SaleOrder.SENT]).count()
        out.append(Task(f"{n} open quotation(s)", n, "/sales/quotations/", "bi-file-earmark"))
    if u.has_role(*R.INVOICE):
        n = sum(1 for so in SaleOrder.objects.for_company(request.company).filter(
            state=SaleOrder.SALE).prefetch_related("lines__product")
            if so.invoice_status() == "to_invoice")
        out.append(Task(f"{n} order(s) to invoice", n, "/sales/to-invoice/", "bi-receipt"))
    return out


@registry.register_reminders
def sales_reminders(company):
    from .models import SaleOrder

    today = timezone.localdate()
    out = []
    for so in SaleOrder.objects.for_company(company).filter(
            state=SaleOrder.SENT, validity_date__lt=today,
            validity_date__gte=today - timedelta(days=30)).select_related("customer")[:20]:
        out.append(ReminderSpec(
            key=f"so-expired-{so.pk}", kind="sales",
            roles=["sales_manager"] if so.salesperson_id else ["sales", "sales_manager"],
            users=[so.salesperson_id] if so.salesperson_id else [],
            title=f"Quotation {so} for {so.customer} expired on {so.validity_date:%d %b %Y}",
            explain="The customer has not confirmed and the quoted prices are no longer valid.",
            impact="An open quotation that nobody follows up is usually a lost sale.",
            recommendation="Call the customer, then confirm, renew or cancel the quotation.",
            basis="Quotation validity date.", url=so.get_absolute_url(),
            action_label="Open quotation", priority="low"))
    late = SaleOrder.objects.for_company(company).filter(
        state=SaleOrder.SALE, commitment_date__lt=today).select_related("customer")
    for so in late[:20]:
        if so.delivery_status() == "delivered":
            continue
        out.append(ReminderSpec(
            key=f"so-late-{so.pk}", kind="sales", roles=["sales_manager", "warehouse"],
            title=f"{so} for {so.customer} was due on {so.commitment_date:%d %b %Y}",
            explain="The promised delivery date has passed and goods are still to ship.",
            impact="Late deliveries hurt the customer relationship and delay invoicing.",
            recommendation="Check stock and the delivery order, and tell the customer the new "
                           "date.", basis="Delivery date on the sales order.",
            url=so.get_absolute_url(), action_label="Open order", priority="medium"))
    return out


def _seed(company, stdout):
    from .demo import seed
    seed(company, stdout)


registry.register_seed(_seed, order=60)
