"""Purchase business logic: vendor prices, RFQs and purchase orders,
approval, receipts and vendor bills."""
import math
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import Sequence
from core.rules import rule
from core.services import audit, exchange_rate, notify, notify_roles

from .models import PurchaseLine, PurchaseOrder, VendorPrice

ZERO = Decimal(0)


def D(v):
    return Decimal(str(v)) if v not in (None, "") else ZERO


# ---------------------------------------------------------------------------
# Vendor prices
# ---------------------------------------------------------------------------
def vendor_prices(company, product, vendor=None, on=None):
    on = on or timezone.localdate()
    qs = VendorPrice.objects.for_company(company).filter(product=product, is_active=True).filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=on)).filter(
        Q(valid_to__isnull=True) | Q(valid_to__gte=on))
    if vendor is not None:
        qs = qs.filter(vendor=vendor.commercial_partner)
    return qs.select_related("vendor", "currency").order_by("priority", "price", "id")


def preferred_price(company, product, vendor=None, on=None):
    return vendor_prices(company, product, vendor, on).first()


def round_to_moq(qty, vp):
    """Round a need up to the vendor's MOQ and order multiple."""
    qty = D(qty)
    if qty <= 0:
        return ZERO
    if vp is None:
        return Decimal(math.ceil(qty))
    qty = max(qty, vp.min_qty)
    mult = vp.order_multiple or 1
    return (Decimal(math.ceil(qty / mult)) * mult).quantize(Decimal("0.0001"))


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
@transaction.atomic
def create_rfq(company, vendor, lines, *, user=None, warehouse=None, currency=None,
               origin="", date_order=None, payment_term=None, **extra):
    """A request for quotation. ``lines``: dicts with ``product`` and
    ``quantity`` and optionally ``price_unit``, ``discount``, ``taxes``,
    ``description``, ``date_planned``, ``plan_ref``. Prices default to the
    vendor's price list, converted to the order currency."""
    from inventory.models import Warehouse

    vendor = vendor.commercial_partner
    if not vendor.is_vendor:
        raise ValidationError(f"{vendor} is not marked as a vendor.")
    warehouse = warehouse or Warehouse.objects.for_company(company).filter(
        is_active=True).first()
    if warehouse is None:
        raise ValidationError("Create a warehouse first.")
    first_vp = next((preferred_price(company, ln["product"], vendor) for ln in lines), None)
    currency = currency or (first_vp.currency if first_vp else company.currency)
    po = PurchaseOrder.objects.create(
        company=company, name=Sequence.next(company, "rfq", prefix="PO/{year}/"),
        vendor=vendor, currency=currency, warehouse=warehouse, origin=origin, created_by=user,
        date_order=date_order or timezone.localdate(), payment_term=payment_term,
        country_of_origin=vendor.country, **extra)
    for n, ln in enumerate(lines, start=1):
        add_line(po, sequence=n * 10, **ln)
    compute_order(po)
    audit(user, "create", f"Created RFQ {po} for {vendor}", po.name, company=company)
    return po


def add_line(po, product, quantity, price_unit=None, discount=0, taxes=None, description="",
             date_planned=None, sequence=10, plan_ref=""):
    from accounting.services import settings_for

    vp = preferred_price(po.company, product, po.vendor, po.date_order)
    if price_unit is None:
        price_unit = ZERO
        if vp:
            price_unit = vp.price if vp.currency_id == po.currency_id else \
                vp.price * exchange_rate(po.company, vp.currency, po.date_order) / \
                exchange_rate(po.company, po.currency, po.date_order)
    lead = vp.lead_time_days if vp else 30
    line = PurchaseLine.objects.create(
        order=po, sequence=sequence, product=product, quantity=D(quantity),
        description=description or (f"[{vp.vendor_code}] " if vp and vp.vendor_code else "")
        + product.name, price_unit=D(price_unit).quantize(Decimal("0.0001")),
        discount=D(discount), date_planned=date_planned or po.date_order + timedelta(days=lead),
        plan_ref=plan_ref)
    if taxes is None:
        s = settings_for(po.company)
        taxes = [s.default_purchase_tax] if s and s.default_purchase_tax and \
            not po.is_import else []
    line.taxes.set(taxes)
    return line


def compute_order(po):
    cur = po.currency
    untaxed = tax = ZERO
    for ln in po.lines.prefetch_related("taxes"):
        gross = ln.quantity * ln.net_price
        base, t_amt = gross, ZERO
        for t in ln.taxes.all():
            b, a = t.split(gross)
            base = b if t.price_include else base
            t_amt += a
        ln.subtotal, ln.total = cur.round(base), cur.round(base + t_amt)
        ln.save(update_fields=["subtotal", "total"])
        untaxed += ln.subtotal
        tax += ln.total - ln.subtotal
    po.amount_untaxed, po.amount_tax, po.amount_total = untaxed, tax, untaxed + tax
    try:
        rate = exchange_rate(po.company, cur, po.date_order)
    except LookupError:
        rate = None
    po.amount_total_company = (po.amount_total * rate).quantize(Decimal("0.01")) \
        if rate is not None else ZERO
    planned = [ln.date_planned for ln in po.lines.all() if ln.date_planned]
    po.date_planned = max(planned) if planned else po.date_planned
    po.save(update_fields=["amount_untaxed", "amount_tax", "amount_total",
                           "amount_total_company", "date_planned"])
    return po


def order_warnings(po):
    """Things the buyer should see before confirming."""
    out = []
    for ln in po.lines.select_related("product"):
        vp = preferred_price(po.company, ln.product, po.vendor, po.date_order)
        if vp is None:
            out.append(f"{ln.product.name}: no price list entry for {po.vendor}.")
        elif ln.quantity < vp.min_qty:
            out.append(f"{ln.product.name}: {ln.quantity:g} is below the vendor's minimum "
                       f"order quantity of {vp.min_qty:g}.")
        reg = ln.product.category.is_regulated
        if reg and not ln.product.is_registered_in(po.company.country):
            out.append(f"{ln.product.name} is not registered in {po.company.country}: it "
                       f"cannot be imported or sold there.")
    if po.is_import and any(ln.product.category.is_regulated for ln in po.lines.all()):
        if not po.import_permit_no:
            out.append("Regulated products from abroad need an import permit number before "
                       "the order is confirmed.")
        elif po.import_permit_expiry and po.import_permit_expiry < (
                po.date_planned or po.date_order):
            out.append("The import permit expires before the goods are expected.")
        if not po.incoterm:
            out.append("Choose the incoterm agreed with the vendor.")
    return out


def _blocking(po):
    """Warnings that stop a confirmation (the others are advice)."""
    return [w for w in order_warnings(po) if "import permit" in w or "not registered" in w]


@transaction.atomic
def mark_sent(user, po):
    if po.state != PurchaseOrder.RFQ:
        raise ValidationError("Only new RFQs can be marked as sent.")
    po.state = PurchaseOrder.SENT
    po.save(update_fields=["state"])
    audit(user, "update", f"Sent RFQ {po} to {po.vendor}", po.name, company=po.company)
    return po


@transaction.atomic
def confirm_order(user, po):
    """Turn an RFQ into a purchase order. Orders at or above the approval
    value wait for the General Manager or management."""
    if po.state not in (PurchaseOrder.RFQ, PurchaseOrder.SENT):
        raise ValidationError("This order is not an open RFQ.")
    if not po.lines.exists():
        raise ValidationError("Add at least one product.")
    if any(ln.quantity <= 0 for ln in po.lines.all()):
        raise ValidationError("Quantities must be greater than zero.")
    blocking = _blocking(po)
    if blocking:
        raise ValidationError(blocking)
    compute_order(po)
    if po.amount_total_company == 0 and po.amount_total:
        raise ValidationError(f"Enter an exchange rate for {po.currency}.")
    if po.amount_total_company >= rule("po_approval_value", po.company):
        po.state = PurchaseOrder.TO_APPROVE
        po.save(update_fields=["state"])
        audit(user, "submit", f"Submitted {po} for approval "
                              f"({po.amount_total_company:,.2f} {po.company.currency})",
              po.name, company=po.company)
        notify_roles(["gm", "management"], f"Purchase order {po} ({po.vendor}, "
                                           f"{po.amount_total_company:,.2f} "
                                           f"{po.company.currency}) needs your approval.",
                     po.get_absolute_url(), level="warning", company=po.company)
        return po
    return _confirm(user, po)


@transaction.atomic
def approve_order(user, po):
    if po.state != PurchaseOrder.TO_APPROVE:
        raise ValidationError("This order is not waiting for approval.")
    if not user.has_role("gm", "management"):
        raise ValidationError("Only the General Manager or management can approve.")
    if po.created_by_id == user.pk:
        raise ValidationError("The person who prepared the order cannot approve it.")
    po.approved_by, po.approved_at = user, timezone.now()
    po.save(update_fields=["approved_by", "approved_at"])
    audit(user, "approve", f"Approved purchase order {po}", po.name, company=po.company)
    return _confirm(user, po)


@transaction.atomic
def reject_order(user, po, comment):
    if po.state != PurchaseOrder.TO_APPROVE:
        raise ValidationError("This order is not waiting for approval.")
    if not comment:
        raise ValidationError("Give a reason.")
    po.state = PurchaseOrder.RFQ
    po.save(update_fields=["state"])
    audit(user, "reject", f"Sent back purchase order {po}", po.name, new=comment,
          company=po.company)
    if po.created_by:
        notify(po.created_by, f"Purchase order {po} was sent back: {comment}",
               po.get_absolute_url(), level="warning")
    return po


def _confirm(user, po):
    from inventory import services as inv
    from inventory.models import Picking

    rate = exchange_rate(po.company, po.currency, po.date_order)
    goods = [ln for ln in po.lines.select_related("product") if
             ln.product.product_type == ln.product.GOODS]
    if goods:
        inv.create_picking(po.company, Picking.RECEIPT, po.warehouse, [
            {"product": ln.product, "quantity": ln.quantity, "purchase_line": ln,
             "price_unit": (ln.net_price * rate).quantize(Decimal("0.000001"))}
            for ln in goods], user=user, partner=po.vendor, origin=po.name,
            scheduled_date=po.date_planned)
    po.state, po.confirmed_at = PurchaseOrder.PURCHASE, timezone.now()
    po.save(update_fields=["state", "confirmed_at"])
    audit(user, "approve", f"Confirmed purchase order {po} "
                           f"({po.amount_total:,.2f} {po.currency})", po.name,
          company=po.company)
    notify_roles(["warehouse", "inventory"], f"Purchase order {po} from {po.vendor} confirmed: "
                                             f"expected {po.date_planned:%d %b %Y}."
                 if po.date_planned else f"Purchase order {po} confirmed.",
                 "/inventory/receipts/", company=po.company, email=False)
    return po


@transaction.atomic
def cancel_order(user, po):
    from inventory import services as inv
    from inventory.models import Picking

    if po.state in (PurchaseOrder.DONE, PurchaseOrder.CANCELLED):
        raise ValidationError("This order is already closed.")
    if any(ln.qty_received or ln.qty_billed for ln in po.lines.all()):
        raise ValidationError("Goods were received or billed: return them instead of "
                              "cancelling.")
    for p in Picking.objects.filter(moves__purchase_line__order=po).exclude(
            state__in=[Picking.DONE, Picking.CANCELLED]).distinct():
        inv.cancel_picking(user, p)
    po.state = PurchaseOrder.CANCELLED
    po.save(update_fields=["state"])
    audit(user, "cancel", f"Cancelled {po}", po.name, company=po.company)
    return po


def refresh_received(po):
    """Received quantity per line: done receipts less returns to the vendor."""
    from inventory.models import Picking, StockMove

    for ln in po.lines.all():
        got = StockMove.objects.filter(purchase_line=ln, state=StockMove.DONE,
                                       picking__kind=Picking.RECEIPT).aggregate(
            t=Sum("quantity"))["t"] or ZERO
        back = StockMove.objects.filter(origin_move__purchase_line=ln, state=StockMove.DONE,
                                        picking__kind=Picking.RETURN_OUT).aggregate(
            t=Sum("quantity"))["t"] or ZERO
        ln.qty_received = got - back
        ln.save(update_fields=["qty_received"])
    _maybe_done(po)


def refresh_billed(po):
    from accounting.models import Invoice

    for ln in po.lines.all():
        qty = ZERO
        for il in ln.invoice_lines.select_related("invoice").exclude(
                invoice__state=Invoice.CANCELLED):
            qty += il.quantity if il.invoice.kind == Invoice.IN_INVOICE else -il.quantity
        ln.qty_billed = qty
        ln.save(update_fields=["qty_billed"])
    _maybe_done(po)


def _maybe_done(po):
    if po.state != PurchaseOrder.PURCHASE:
        return
    lines = list(po.lines.select_related("product"))
    received = all(ln.qty_received >= ln.quantity for ln in lines
                   if ln.product.product_type == ln.product.GOODS)
    billed = all(ln.qty_billed >= (ln.qty_received if ln.product.product_type ==
                                   ln.product.GOODS else ln.quantity) for ln in lines)
    if received and billed:
        po.state = PurchaseOrder.DONE
        po.save(update_fields=["state"])


def on_picking_done(sender, picking, **kw):
    """Receipts and returns to the vendor update the received quantities."""
    orders = set()
    for m in picking.moves.select_related("purchase_line", "origin_move__purchase_line"):
        line = m.purchase_line or (m.origin_move.purchase_line if m.origin_move_id else None)
        if line is not None:
            orders.add(line.order_id)
    for po in PurchaseOrder.objects.filter(pk__in=orders):
        refresh_received(po)


def on_invoice_changed(sender, invoice, **kw):
    """Bills and vendor credit notes update the billed quantities. A credit
    note's lines are linked to the purchase lines of the bill it credits."""
    from accounting.models import Invoice

    if invoice.kind not in (Invoice.IN_INVOICE, Invoice.IN_REFUND):
        return
    if invoice.kind == Invoice.IN_REFUND and invoice.reversed_of_id:
        originals = list(invoice.reversed_of.lines.prefetch_related("purchase_lines"))
        for il in invoice.lines.all():
            if il.purchase_lines.exists():
                continue
            src = next((o for o in originals if o.product_id == il.product_id
                        and o.description == il.description), None)
            if src is not None:
                for pl in src.purchase_lines.all():
                    pl.invoice_lines.add(il)
    for po in orders_for_bill(invoice):
        refresh_billed(po)


def receipt_unit_cost(line):
    """Average receipt cost (company currency) of what was received on a line."""
    from inventory.models import ValuationLayer

    agg = ValuationLayer.objects.filter(move__purchase_line=line, quantity__gt=0,
                                        parent=None).aggregate(q=Sum("quantity"), v=Sum("value"))
    if agg["q"]:
        return agg["v"] / agg["q"]
    return None


@transaction.atomic
def create_bill(user, po, ref=""):
    """A draft vendor bill for what was received and not billed yet (services:
    ordered and not billed)."""
    from accounting import services as acc
    from accounting.models import Invoice

    if po.state not in (PurchaseOrder.PURCHASE, PurchaseOrder.DONE):
        raise ValidationError("Confirm the order before billing it.")
    rows = []
    for ln in po.lines.select_related("product").prefetch_related("taxes"):
        qty = ln.qty_to_bill
        if qty <= 0:
            continue
        unit_cost = receipt_unit_cost(ln) if ln.product.product_type == ln.product.GOODS \
            else None
        rows.append((ln, {"product": ln.product, "description": f"{po.name}: {ln.description}",
                          "quantity": qty, "price_unit": ln.price_unit,
                          "discount": ln.discount, "taxes": list(ln.taxes.all()),
                          "expected_cost": (unit_cost * qty).quantize(Decimal("0.01"))
                          if unit_cost is not None else None}))
    if not rows:
        raise ValidationError("Nothing to bill: receive the goods first.")
    bill = acc.create_invoice(po.company, Invoice.IN_INVOICE, po.vendor, [r for _, r in rows],
                              user=user, currency=po.currency, payment_term=po.payment_term,
                              ref=ref or po.vendor_ref, origin=po.name)
    for (ln, _), il in zip(rows, bill.lines.order_by("sequence", "id")):
        ln.invoice_lines.add(il)
    refresh_billed(po)
    audit(user, "create", f"Created draft bill for {po}", po.name, company=po.company)
    return bill


def orders_for_bill(bill):
    return PurchaseOrder.objects.filter(lines__invoice_lines__invoice=bill).distinct()


def open_po_qty(company, product):
    """Ordered and not yet received, in confirmed orders (for planning)."""
    total = ZERO
    for ln in PurchaseLine.objects.filter(order__company=company, product=product,
                                          order__state=PurchaseOrder.PURCHASE):
        total += max(ZERO, ln.quantity - ln.qty_received)
    return total


def incoming(company, product):
    """Confirmed purchase lines still to arrive: [(line, qty, date)]."""
    out = []
    for ln in PurchaseLine.objects.filter(order__company=company, product=product,
                                          order__state=PurchaseOrder.PURCHASE
                                          ).select_related("order"):
        left = ln.quantity - ln.qty_received
        if left > 0:
            out.append((ln, left, ln.date_planned or ln.order.date_planned))
    return out
