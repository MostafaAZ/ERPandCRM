"""How the purchase app plugs into the shell (see core/registry.py)."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from core import registry
from core.registry import NavItem, ReminderSpec, SearchResult, Task

from . import roles as R

registry.register_rule(
    "po_approval_value", "Purchase order approval threshold", 250000, "company currency", 0,
    1000000000, "Purchase orders worth this much or more (with taxes, in company currency) "
                "need approval by the General Manager or management.", module="purchase")


def _connect():
    from accounting.models import Invoice
    from accounting.signals import invoice_changed
    from inventory.models import Picking
    from inventory.signals import picking_done

    from .services import on_invoice_changed, on_picking_done
    picking_done.connect(on_picking_done, sender=Picking, dispatch_uid="purchase-picking-done")
    invoice_changed.connect(on_invoice_changed, sender=Invoice,
                            dispatch_uid="purchase-invoice-changed")


_connect()


def _to_approve(request):
    from .models import PurchaseOrder
    return PurchaseOrder.objects.for_company(request.company).filter(
        state=PurchaseOrder.TO_APPROVE).count()


registry.register_nav("purchase", "Purchase", "bi-bag", order=40, items=[
    NavItem("Requests for quotation", "purchase:rfqs", roles=R.VIEW, order=10),
    NavItem("Purchase orders", "purchase:orders", roles=R.VIEW, order=11),
    NavItem("To approve", "purchase:to_approve", roles=R.APPROVE, badge=_to_approve, order=12),
    NavItem("To bill", "purchase:to_bill", roles=R.BILL, order=13),
    NavItem("Vendor prices", "purchase:prices", roles=R.VIEW, order=20, group="config"),
    NavItem("Vendors", "purchase:vendors", roles=R.VIEW, order=21),
    NavItem("Purchase analysis", "purchase:analysis", roles=R.ANALYSIS, order=30, group="reports"),
])


@registry.register_search
def search_purchase(request, q):
    from .models import PurchaseOrder

    if not request.user.has_role(*R.VIEW):
        return []
    return [SearchResult("Purchase orders", f"{po} – {po.vendor}", po.get_absolute_url(),
                         po.get_state_display())
            for po in PurchaseOrder.objects.for_company(request.company).filter(
                Q(name__icontains=q) | Q(vendor__name__icontains=q) |
                Q(vendor_ref__icontains=q)).select_related("vendor")[:15]]


@registry.register_tasks
def purchase_tasks(request):
    from .models import PurchaseOrder

    u, c, out = request.user, request.company, []
    qs = PurchaseOrder.objects.for_company(c)
    if u.has_role(*R.APPROVE):
        n = qs.filter(state=PurchaseOrder.TO_APPROVE).count()
        out.append(Task(f"{n} purchase order(s) to approve", n, "/purchase/to-approve/",
                        "bi-check2-square"))
    if u.has_role("procurement"):
        n = qs.filter(state__in=[PurchaseOrder.RFQ, PurchaseOrder.SENT]).count()
        out.append(Task(f"{n} open RFQ(s)", n, "/purchase/rfqs/", "bi-envelope"))
    return out


@registry.register_reminders
def purchase_reminders(company):
    from .models import PurchaseOrder

    today = timezone.localdate()
    out = []
    late = PurchaseOrder.objects.for_company(company).filter(
        state=PurchaseOrder.PURCHASE, date_planned__lt=today - timedelta(days=3)
    ).select_related("vendor")
    for po in late[:20]:
        if po.receipt_status() == "received":
            continue
        days = (today - po.date_planned).days
        out.append(ReminderSpec(
            key=f"po-late-{po.pk}", kind="purchase", roles=["procurement"],
            title=f"{po} from {po.vendor} is {days} days late",
            explain=f"The goods were expected on {po.date_planned:%d %b %Y} and have not all "
                    f"arrived.",
            impact="Late stock can leave customers without product and push cold-chain "
                   "items into short shelf life on arrival.",
            recommendation="Ask the vendor for the shipping status and update the expected "
                           "date, or find another source.",
            basis="Expected arrival date on the purchase order and the quantities received.",
            url=po.get_absolute_url(), action_label="Open order",
            priority="high" if days > 14 else "medium"))
    permits = PurchaseOrder.objects.for_company(company).filter(
        state__in=[PurchaseOrder.RFQ, PurchaseOrder.SENT, PurchaseOrder.PURCHASE],
        import_permit_expiry__isnull=False,
        import_permit_expiry__lte=today + timedelta(days=30))
    for po in permits[:20]:
        if po.receipt_status() == "received":
            continue
        out.append(ReminderSpec(
            key=f"po-permit-{po.pk}", kind="purchase", roles=["procurement", "regulatory"],
            title=f"Import permit of {po} expires on {po.import_permit_expiry:%d %b %Y}",
            explain=f"Permit {po.import_permit_no} for {po} expires soon and the goods have "
                    f"not all arrived.",
            impact="Goods arriving after the permit expires can be held at customs.",
            recommendation="Renew the permit or ask the vendor to ship before it expires.",
            basis="Permit expiry date on the purchase order.", url=po.get_absolute_url(),
            action_label="Open order", priority="high"))
    return out


def _seed(company, stdout):
    from .demo import seed
    seed(company, stdout)


registry.register_seed(_seed, order=55)
