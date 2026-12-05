"""Integration points with the ERP (sales and inventory apps).

The CRM is built before the ERP apps exist on its branch. Each function here
calls the ERP service named in ``docs/ARCHITECTURE.md`` when the app is
installed, and otherwise falls back to a stub, so the CRM works on its own
and switches over by itself after the branches merge. See
``docs/crm/NOTES.md``.
"""
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from importlib import import_module

from django.apps import apps
from django.utils import timezone


class IntegrationUnavailable(Exception):
    """The ERP app that provides this service is not installed."""


def erp_available(app_label):
    return apps.is_installed(app_label) and _service(app_label) is not None


def _service(app_label):
    try:
        return import_module(f"{app_label}.services")
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# 1. New quotation from an opportunity
# ---------------------------------------------------------------------------
def quotation_lines(opportunity):
    return [{"product": lp.product, "quantity": lp.quantity,
             **({"price_unit": lp.price_unit} if lp.price_unit is not None else {})}
            for lp in opportunity.products.select_related("product")]


def quotation_blockers(opportunity):
    """Why the products of interest cannot be sold to this customer
    (``Product.sale_blockers`` from the foundation): {product: [reasons]}."""
    if not opportunity.partner_id:
        return {}
    out = {}
    for lp in opportunity.products.select_related("product"):
        reasons = lp.product.sale_blockers(opportunity.partner)
        if reasons:
            out[lp.product] = reasons
    return out


def create_quotation(opportunity, user):
    """Create a draft quotation in the ERP sales app for the opportunity's
    customer and products of interest. Raises ``IntegrationUnavailable``
    before the merge."""
    if not opportunity.partner_id:
        raise ValueError("Link the opportunity to a customer first.")
    if not opportunity.products.exists():
        raise ValueError("Add the products of interest first.")
    svc = _service("sales") if apps.is_installed("sales") else None
    if svc is None or not hasattr(svc, "create_quotation"):
        raise IntegrationUnavailable(
            "Quotations are made in the ERP sales app, which is not installed yet.")
    return svc.create_quotation(
        company=opportunity.company, customer=opportunity.partner,
        lines=quotation_lines(opportunity), user=user,
        origin=quotation_origin(opportunity), note=opportunity.name)


# ---------------------------------------------------------------------------
# 2. Near-expiry lots for offer activities
# ---------------------------------------------------------------------------
def near_expiry_lots(company, product=None, customer=None):
    """Lots the ERP says should be offered before they are written off.
    Empty list until the inventory app is installed."""
    svc = _service("inventory") if apps.is_installed("inventory") else None
    if svc is None or not hasattr(svc, "near_expiry_lots"):
        return []
    return list(svc.near_expiry_lots(company, product=product, customer=customer))


def lot_url(activity):
    """Link to the offered lot once the ERP is merged; '' before."""
    if not activity.lot_id or not apps.is_installed("inventory"):
        return ""
    try:
        from inventory.models import Lot  # noqa: WPS433 (exists after the merge)
    except ImportError:
        return ""
    lot = Lot.objects.filter(pk=activity.lot_id).first()
    return lot.get_absolute_url() if lot else ""


# ---------------------------------------------------------------------------
# 3. Purchase history and lapsed customers
# ---------------------------------------------------------------------------
def customer_sales_summary(company, customer):
    """{"last_order_date", "revenue_12m", "orders_12m", "top_products",
    "source"}. ``source`` is "erp" when the ERP answered, or "crm" for the
    stand-in built from won opportunities before the merge."""
    svc = _service("sales") if apps.is_installed("sales") else None
    if svc is not None and hasattr(svc, "customer_sales_summary"):
        data = dict(svc.customer_sales_summary(company, customer))
        data["source"] = "erp"
        return data
    return _summary_from_won_deals(company, customer)


def _summary_from_won_deals(company, customer):
    from .models import Lead, LeadProduct

    top = customer.commercial_partner
    since = timezone.now() - timedelta(days=365)
    won = Lead.objects.filter(company=company, won_at__isnull=False).filter(
        partner__in=[top, *top.children.all()])
    last = won.order_by("-won_at").values_list("won_at", flat=True).first()
    recent = won.filter(won_at__gte=since)
    qty = Counter()
    products = {}
    for lp in LeadProduct.objects.filter(lead__in=recent).select_related("product"):
        qty[lp.product_id] += lp.quantity
        products[lp.product_id] = lp.product
    return {"last_order_date": timezone.localtime(last).date() if last else None,
            "revenue_12m": sum((x.expected_revenue for x in recent), Decimal(0)),
            "orders_12m": recent.count(),
            "top_products": [(products[pk], q) for pk, q in qty.most_common(5)],
            "source": "crm"}


def lapsed_customers(company, days=None, min_orders=None):
    """Regular customers who have not bought for ``days`` (business rule
    ``crm_lapsed_customer_days``). Regular: at least ``min_orders`` orders
    in the last 12 months (``crm_lapsed_min_orders``). Returns
    [(partner, summary, days_since_last_order)], biggest buyers first."""
    from contacts.models import Partner
    from core.rules import rule_int

    days = days if days is not None else rule_int("crm_lapsed_customer_days", company)
    min_orders = min_orders if min_orders is not None else rule_int("crm_lapsed_min_orders",
                                                                    company)
    today = timezone.localdate()
    out = []
    for p in Partner.objects.for_company(company).filter(is_customer=True, is_company=True,
                                                         parent__isnull=True, is_active=True):
        s = customer_sales_summary(company, p)
        last = s.get("last_order_date")
        if last is None:
            continue
        since = (today - last).days
        if since >= days and s.get("orders_12m", 0) >= min_orders:
            out.append((p, s, since))
    out.sort(key=lambda x: -x[1].get("revenue_12m", 0))
    return out


def status_summary():
    """What is connected, for the NOTES page and the settings screen."""
    return [
        ("New quotation from an opportunity", "sales.services.create_quotation",
         erp_available("sales")),
        ("Near-expiry lots for offers", "inventory.services.near_expiry_lots",
         erp_available("inventory")),
        ("Customer purchase history", "sales.services.customer_sales_summary",
         erp_available("sales")),
    ]


# ---------------------------------------------------------------------------
# Documents shown on CRM record pages (read only)
# ---------------------------------------------------------------------------
QUOTATION_STATES = ("draft", "sent", "to_approve")
ORDER_STATES = ("sale", "done")


def _doc(so):
    return {"name": so.name, "state": so.state, "state_label": so.get_state_display(),
            "date": so.date_order, "total": so.amount_total, "currency": so.currency.code,
            "url": so.get_absolute_url(),
            "is_quotation": so.state in QUOTATION_STATES, "is_order": so.state in ORDER_STATES}


def _sale_orders():
    if not apps.is_installed("sales"):
        return None
    try:
        from sales.models import SaleOrder
    except ImportError:
        return None
    return SaleOrder


def quotation_origin(opportunity):
    return f"CRM opportunity {opportunity.number}"


def opportunity_documents(opportunity):
    """Quotations and orders made from this opportunity (the ERP records the
    opportunity number as their origin). [] before the merge."""
    SaleOrder = _sale_orders()
    if SaleOrder is None:
        return []
    qs = SaleOrder.objects.filter(company=opportunity.company,
                                  origin=quotation_origin(opportunity)).exclude(
        state="cancelled").select_related("currency").order_by("-date_order", "-pk")
    return [_doc(so) for so in qs]


def customer_orders(company, customer, limit=10):
    """The customer's latest quotations and orders in the ERP. [] before the
    merge."""
    SaleOrder = _sale_orders()
    if SaleOrder is None:
        return []
    top = customer.commercial_partner
    qs = SaleOrder.objects.filter(company=company, customer=top).exclude(
        state="cancelled").select_related("currency").order_by("-date_order", "-pk")[:limit]
    return [_doc(so) for so in qs]
