"""Sales: pricing, quotations and orders with the animal-health checks,
credit control and discount approval, deliveries, invoices and customer
returns. ``create_quotation`` and ``customer_sales_summary`` are the
CRM's entry points (see docs/ARCHITECTURE.md)."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import Sequence
from core.rules import rule, rule_int
from core.services import audit, exchange_rate, notify, notify_roles

from .models import CustomerTerms, PricelistItem, SaleLine, SaleOrder

ZERO = Decimal(0)


def D(v):
    return v if isinstance(v, Decimal) else Decimal(str(v or 0))


# ---------------------------------------------------------------------------
# Terms and prices
# ---------------------------------------------------------------------------
def terms_for(company, customer):
    return CustomerTerms.objects.filter(company=company,
                                        partner=customer.commercial_partner).first()


def _to_currency(company, amount, src, dest, on):
    if src == dest:
        return amount
    return amount * exchange_rate(company, src, on) / exchange_rate(company, dest, on)


def price_for(company, product, quantity=1, pricelist=None, currency=None, on=None):
    """Unit price before line discounts, in ``currency`` (default: the
    price list's or the company's)."""
    on = on or timezone.localdate()
    currency = currency or (pricelist.currency if pricelist else company.currency)
    base = D(product.list_price)
    price, price_cur = base, company.currency
    if pricelist is not None:
        cats = [c for c in (product.category_id, product.category.parent_id) if c]
        items = PricelistItem.objects.filter(pricelist=pricelist, min_qty__lte=D(quantity)).filter(
            Q(product=product) | Q(product__isnull=True, category_id__in=cats) |
            Q(product__isnull=True, category__isnull=True)).filter(
            Q(valid_from__isnull=True) | Q(valid_from__lte=on)).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gte=on))
        best = sorted(items, key=lambda i: (-i.specificity, -i.min_qty, i.pk))
        if best:
            item = best[0]
            if item.kind == PricelistItem.FIXED:
                price, price_cur = item.value, pricelist.currency
            else:
                price = base * (1 - item.value / 100)
    return D(_to_currency(company, D(price), price_cur, currency, on)).quantize(Decimal("0.0001"))


# ---------------------------------------------------------------------------
# Quotations
# ---------------------------------------------------------------------------
def create_order(company, customer, lines, *, user=None, warehouse=None, origin="", note="",
                 currency=None, pricelist=None, payment_term=None, date_order=None,
                 salesperson=None, **extra):
    """A draft quotation. ``lines``: dicts with ``product``, ``quantity`` and
    optionally ``price_unit``, ``discount``, ``taxes``, ``lot``,
    ``description``."""
    from inventory.models import Warehouse

    customer = customer.commercial_partner
    if not customer.is_customer:
        raise ValidationError(f"{customer} is not marked as a customer.")
    warehouse = warehouse or Warehouse.objects.for_company(company).filter(
        is_active=True).order_by("pk").first()
    if warehouse is None:
        raise ValidationError("Create a warehouse first.")
    terms = terms_for(company, customer)
    pricelist = pricelist or (terms.pricelist if terms else None)
    date_order = date_order or timezone.localdate()
    so = SaleOrder.objects.create(
        company=company, name=Sequence.next(company, "sale", prefix="SO/{year}/"),
        customer=customer, currency=currency or (pricelist.currency if pricelist
                                                 else company.currency),
        pricelist=pricelist, payment_term=payment_term or (terms.payment_term if terms
                                                           else None),
        warehouse=warehouse, origin=origin, note=note, date_order=date_order,
        validity_date=date_order + timedelta(days=rule_int("quotation_validity_days", company)),
        salesperson=salesperson or customer.salesperson or user, created_by=user, **extra)
    for n, ln in enumerate(lines, start=1):
        add_line(so, sequence=n * 10, **ln)
    compute_order(so)
    audit(user, "create", f"Created quotation {so} for {customer}", so.name, company=company)
    return so


def create_quotation(*, company, customer, lines, user, origin="", note=""):
    """Entry point for the CRM (signature fixed in docs/ARCHITECTURE.md)."""
    return create_order(company, customer, lines, user=user, origin=origin, note=note)


def add_line(so, product, quantity, price_unit=None, discount=0, taxes=None, description="",
             lot=None, sequence=10):
    from accounting.services import settings_for

    quantity = D(quantity)
    listed = price_for(so.company, product, quantity, so.pricelist, so.currency, so.date_order)
    line = SaleLine.objects.create(
        order=so, sequence=sequence, product=product, quantity=quantity,
        description=description or product.name, lot=lot, list_price=listed,
        price_unit=D(price_unit if price_unit is not None else listed).quantize(
            Decimal("0.0001")), discount=D(discount))
    if taxes is None:
        s = settings_for(so.company)
        export = so.customer.country_id and so.customer.country_id != so.company.country_id
        taxes = [s.default_sale_tax] if s and s.default_sale_tax and not export else []
    line.taxes.set(taxes)
    return line


def compute_order(so):
    cur = so.currency
    untaxed = tax = ZERO
    for ln in so.lines.prefetch_related("taxes"):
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
    so.amount_untaxed, so.amount_tax, so.amount_total = untaxed, tax, untaxed + tax
    try:
        rate = exchange_rate(so.company, cur, so.date_order)
        so.amount_total_company = (so.amount_total * rate).quantize(Decimal("0.01"))
    except LookupError:
        so.amount_total_company = ZERO
    so.save(update_fields=["amount_untaxed", "amount_tax", "amount_total",
                           "amount_total_company"])
    return so


def mark_sent(user, so):
    if so.state != SaleOrder.DRAFT:
        raise ValidationError("Only draft quotations can be marked as sent.")
    so.state = SaleOrder.SENT
    so.save(update_fields=["state"])
    audit(user, "update", f"Sent quotation {so} to {so.customer}", so.name, company=so.company)
    return so


# ---------------------------------------------------------------------------
# Checks before confirmation
# ---------------------------------------------------------------------------
def credit_exposure(company, customer):
    """What the customer owes plus confirmed orders not invoiced yet
    (company currency, with taxes)."""
    from accounting.services import partner_balance

    owed = partner_balance(company, customer.commercial_partner)
    pending = ZERO
    for so in SaleOrder.objects.for_company(company).filter(
            customer=customer.commercial_partner, state=SaleOrder.SALE).prefetch_related(
            "lines"):
        if not so.amount_total:
            continue
        share = sum((ln.total * max(ZERO, ln.quantity - ln.qty_invoiced) / ln.quantity
                     for ln in so.lines.all() if ln.quantity), ZERO)
        pending += share * so.amount_total_company / so.amount_total
    return (owed + pending).quantize(Decimal("0.01"))


def shelf_days_required(so, product):
    from inventory.services import min_sale_days

    terms = terms_for(so.company, so.customer)
    return max(min_sale_days(product, so.company),
               (terms.min_shelf_life_days or 0) if terms else 0)


def check_order(so):
    """``(blockers, approvals, warnings)``. Blockers stop the confirmation
    (licence, registration, cold chain, shelf life, credit hold); approvals
    send the order to a manager (credit limit, discount); warnings inform."""
    from inventory.services import available_to_sell

    blockers, approvals, warnings = [], [], []
    customer, company = so.customer, so.company
    if not customer.is_active:
        blockers.append(f"{customer} is archived.")
    terms = terms_for(company, customer)
    if terms and terms.on_hold:
        blockers.append(f"{customer} is on credit hold" +
                        (f": {terms.hold_reason}." if terms.hold_reason else "."))
    seen = set()
    for ln in so.lines.select_related("product", "lot", "product__category"):
        p = ln.product
        if ln.quantity <= 0:
            blockers.append(f"{p.name}: the quantity must be greater than zero.")
        expiry = ln.lot.expiry_date if ln.lot_id else None
        for reason in p.sale_blockers(customer, expiry_date=expiry):
            if reason not in seen:
                seen.add(reason)
                blockers.append(reason)
        if p.product_type == p.GOODS and so.is_quotation:
            days = shelf_days_required(so, p)
            if ln.lot_id:
                if expiry and expiry < timezone.localdate() + timedelta(days=days):
                    blockers.append(f"Lot {ln.lot.name} of {p.name} has less than {days} "
                                    f"days of shelf life left.")
            else:
                avail = available_to_sell(company, p, so.warehouse.view_location, days)
                if avail < ln.quantity:
                    warnings.append(f"Only {avail:g} of {p.name} in stock with at least {days} "
                                    f"days of shelf life: the rest will wait for stock.")
        limit = rule("sales_discount_approval_pct", company)
        if ln.effective_discount > limit:
            approvals.append({"code": "discount", "roles": ["sales_manager", "gm"],
                              "text": f"{p.name}: {ln.effective_discount:g}% below the price "
                                      f"list (above {limit:g}%)."})
    if terms and terms.credit_limit is not None and so.is_quotation:
        exposure = credit_exposure(company, customer)
        if exposure + so.amount_total_company > terms.credit_limit:
            approvals.append({"code": "credit", "roles": ["finance", "gm"],
                              "text": f"Credit limit {terms.credit_limit:,.2f} exceeded: "
                                      f"{exposure:,.2f} open plus this order "
                                      f"{so.amount_total_company:,.2f}."})
    from accounting.services import open_items
    overdue = open_items(company, customer).filter(
        date_maturity__lt=timezone.localdate() - timedelta(
            days=rule_int("overdue_grace_days", company)), amount_residual__gt=0).exists()
    if overdue:
        warnings.append(f"{customer} has overdue invoices.")
    return blockers, approvals, warnings


# ---------------------------------------------------------------------------
# Confirmation, approval, cancellation
# ---------------------------------------------------------------------------
@transaction.atomic
def confirm_order(user, so):
    if so.state not in (SaleOrder.DRAFT, SaleOrder.SENT):
        raise ValidationError("This quotation is not open.")
    if not so.lines.exists():
        raise ValidationError("Add at least one product.")
    compute_order(so)
    if so.amount_total and not so.amount_total_company:
        raise ValidationError(f"Enter an exchange rate for {so.currency}.")
    blockers, approvals, _ = check_order(so)
    if blockers:
        raise ValidationError(blockers)
    if approvals:
        so.state, so.approval_reasons = SaleOrder.TO_APPROVE, approvals
        so.save(update_fields=["state", "approval_reasons"])
        roles = sorted({r for a in approvals for r in a["roles"]})
        audit(user, "submit", f"Submitted {so} for approval", so.name,
              new="; ".join(a["text"] for a in approvals), company=so.company)
        notify_roles(roles, f"Sales order {so} ({so.customer}) needs your approval: "
                            + " ".join(a["text"] for a in approvals), so.get_absolute_url(),
                     level="warning", company=so.company)
        return so
    return _confirm(user, so)


def can_approve(user, so):
    return all(user.has_role(*a["roles"]) for a in so.approval_reasons)


@transaction.atomic
def approve_order(user, so):
    if so.state != SaleOrder.TO_APPROVE:
        raise ValidationError("This order is not waiting for approval.")
    if not can_approve(user, so):
        raise ValidationError("You cannot approve every reason on this order.")
    if so.created_by_id == user.pk:
        raise ValidationError("The person who prepared the order cannot approve it.")
    blockers, _, _ = check_order(so)
    if blockers:
        raise ValidationError(blockers)
    so.approved_by, so.approved_at = user, timezone.now()
    so.save(update_fields=["approved_by", "approved_at"])
    audit(user, "approve", f"Approved sales order {so}", so.name,
          new="; ".join(a["text"] for a in so.approval_reasons), company=so.company)
    return _confirm(user, so)


@transaction.atomic
def reject_order(user, so, comment):
    if so.state != SaleOrder.TO_APPROVE:
        raise ValidationError("This order is not waiting for approval.")
    if not can_approve(user, so):
        raise ValidationError("You cannot decide on this order.")
    if not comment:
        raise ValidationError("Give a reason.")
    so.state = SaleOrder.DRAFT
    so.save(update_fields=["state"])
    audit(user, "reject", f"Sent back sales order {so}", so.name, new=comment,
          company=so.company)
    for u in {so.created_by, so.salesperson} - {None}:
        notify(u, f"Sales order {so} was sent back: {comment}", so.get_absolute_url(),
               level="warning")
    return so


def _confirm(user, so):
    from inventory import services as inv
    from inventory.models import Picking

    goods = [ln for ln in so.lines.select_related("product") if
             ln.product.product_type == ln.product.GOODS]
    if goods:
        inv.create_picking(so.company, Picking.DELIVERY, so.warehouse, [
            {"product": ln.product, "quantity": ln.quantity, "sale_line": ln, "lot": ln.lot,
             "required_shelf_days": shelf_days_required(so, ln.product)} for ln in goods],
            user=user, partner=so.delivery_address or so.customer, origin=so.name,
            scheduled_date=so.commitment_date)
    so.state, so.confirmed_at = SaleOrder.SALE, timezone.now()
    so.save(update_fields=["state", "confirmed_at"])
    audit(user, "approve", f"Confirmed sales order {so} ({so.amount_total:,.2f} "
                           f"{so.currency})", so.name, company=so.company)
    if goods:
        notify_roles(["warehouse"], f"Sales order {so} for {so.customer} confirmed: "
                                    f"prepare the delivery.", "/inventory/deliveries/",
                     company=so.company, email=False)
    return so


@transaction.atomic
def cancel_order(user, so):
    from inventory import services as inv
    from inventory.models import Picking

    if so.state in (SaleOrder.DONE, SaleOrder.CANCELLED):
        raise ValidationError("This order is already closed.")
    if any(ln.qty_delivered or ln.qty_invoiced for ln in so.lines.all()):
        raise ValidationError("Goods were delivered or invoiced: return them instead of "
                              "cancelling.")
    for p in Picking.objects.filter(moves__sale_line__order=so).exclude(
            state__in=[Picking.DONE, Picking.CANCELLED]).distinct():
        inv.cancel_picking(user, p)
    so.state = SaleOrder.CANCELLED
    so.save(update_fields=["state"])
    audit(user, "cancel", f"Cancelled {so}", so.name, company=so.company)
    return so


# ---------------------------------------------------------------------------
# Deliveries and returns
# ---------------------------------------------------------------------------
def _line_of(move):
    return move.sale_line or (move.origin_move.sale_line if move.origin_move_id else None)


def refresh_delivered(so):
    from inventory.models import Picking, StockMove

    for ln in so.lines.all():
        out = StockMove.objects.filter(sale_line=ln, state=StockMove.DONE,
                                       picking__kind=Picking.DELIVERY).aggregate(
            t=Sum("quantity"))["t"] or ZERO
        back = StockMove.objects.filter(origin_move__sale_line=ln, state=StockMove.DONE,
                                        picking__kind=Picking.RETURN_IN).aggregate(
            t=Sum("quantity"))["t"] or ZERO
        ln.qty_delivered = out - back
        ln.save(update_fields=["qty_delivered"])
    _maybe_done(so)


def _maybe_done(so):
    if so.state != SaleOrder.SALE:
        return
    lines = list(so.lines.select_related("product"))
    delivered = all(ln.qty_delivered >= ln.quantity for ln in lines
                    if ln.product.product_type == ln.product.GOODS)
    if delivered and all(ln.qty_to_invoice <= 0 for ln in lines) and \
            all(ln.qty_invoiced >= (ln.qty_delivered if ln.product.product_type ==
                                    ln.product.GOODS else ln.quantity) for ln in lines):
        so.state = SaleOrder.DONE
        so.save(update_fields=["state"])


def on_picking_done(sender, picking, **kw):
    """Deliveries and customer returns update the delivered quantities; a
    return of invoiced goods also creates a draft credit note."""
    from inventory.models import Picking

    returned = defaultdict(Decimal)
    orders = set()
    for m in picking.moves.select_related("sale_line", "origin_move__sale_line"):
        line = _line_of(m)
        if line is None:
            continue
        orders.add(line.order_id)
        if picking.kind == Picking.RETURN_IN and m.state == m.DONE:
            returned[line] += m.quantity
    for so in SaleOrder.objects.filter(pk__in=orders):
        refresh_delivered(so)
    if returned:
        credit_returned(picking, returned)


def credit_returned(picking, returned):
    """Draft credit notes for returned goods that were already invoiced,
    against the posted invoices of those lines (latest first)."""
    from accounting import services as acc
    from accounting.models import Invoice

    by_invoice = defaultdict(list)
    for line, qty in returned.items():
        line.refresh_from_db()
        # Only what is now invoiced beyond what is delivered needs a credit.
        to_credit = min(qty, max(ZERO, line.qty_invoiced - line.qty_delivered))
        for il in line.invoice_lines.filter(invoice__kind=Invoice.OUT_INVOICE,
                                            invoice__state=Invoice.POSTED).select_related(
                "invoice").order_by("-invoice__invoice_date", "-id"):
            if to_credit <= 0:
                break
            take = min(to_credit, il.quantity)
            by_invoice[il.invoice].append((il, take))
            to_credit -= take
    notes = []
    for inv, rows in by_invoice.items():
        cn = acc.create_credit_note(None, inv, rows, reason=f"return {picking.name}")
        notes.append(cn)
        audit(None, "create", f"Draft credit note for return {picking}", picking.name,
              company=picking.company)
    if notes:
        notify_roles(["finance", "accountant"], f"Return {picking} from {picking.partner}: "
                                                f"{len(notes)} draft credit note(s) to check "
                                                f"and validate.",
                     notes[0].get_absolute_url(), company=picking.company, email=False)
    return notes


# ---------------------------------------------------------------------------
# Invoicing
# ---------------------------------------------------------------------------
def lot_info(line, qty=None):
    """Lots and expiry dates delivered on a sales line, e.g.
    "ND2601A exp. 03/2027 × 20; ND2602B exp. 05/2027 × 5"."""
    from inventory.models import MoveLine, Picking

    parts = defaultdict(Decimal)
    for ml in MoveLine.objects.filter(move__sale_line=line, done=True,
                                      move__picking__kind=Picking.DELIVERY).select_related(
            "lot"):
        if ml.lot:
            parts[(ml.lot.name, ml.lot.expiry_date)] += ml.quantity
    return "; ".join(f"{n}" + (f" exp. {e:%m/%Y}" if e else "") + f" × {q:g}"
                     for (n, e), q in parts.items())


@transaction.atomic
def create_invoice(user, so, invoice_date=None):
    """A draft customer invoice for what was delivered and not invoiced
    (services: ordered and not invoiced), with lots and expiry dates."""
    from accounting import services as acc
    from accounting.models import Invoice

    if so.state not in (SaleOrder.SALE, SaleOrder.DONE):
        raise ValidationError("Confirm the order before invoicing it.")
    rows = []
    for ln in so.lines.select_related("product").prefetch_related("taxes"):
        qty = ln.qty_to_invoice
        if qty <= 0:
            continue
        rows.append((ln, {"product": ln.product, "description": ln.description,
                          "quantity": qty, "price_unit": ln.price_unit,
                          "discount": ln.discount, "taxes": list(ln.taxes.all()),
                          "lot_info": lot_info(ln)}))
    if not rows:
        raise ValidationError("Nothing to invoice: deliver the goods first.")
    inv = acc.create_invoice(so.company, Invoice.OUT_INVOICE, so.customer, [r for _, r in rows],
                             user=user, currency=so.currency, payment_term=so.payment_term,
                             ref=so.client_order_ref, origin=so.name, invoice_date=invoice_date)
    for (ln, _), il in zip(rows, inv.lines.order_by("sequence", "id")):
        ln.invoice_lines.add(il)
    refresh_invoiced(so)
    audit(user, "create", f"Created draft invoice for {so}", so.name, company=so.company)
    return inv


def refresh_invoiced(so):
    from accounting.models import Invoice

    for ln in so.lines.all():
        qty = ZERO
        for il in ln.invoice_lines.select_related("invoice").exclude(
                invoice__state=Invoice.CANCELLED):
            qty += il.quantity if il.invoice.kind == Invoice.OUT_INVOICE else -il.quantity
        ln.qty_invoiced = qty
        ln.save(update_fields=["qty_invoiced"])
    _maybe_done(so)


def orders_for_invoice(inv):
    return SaleOrder.objects.filter(lines__invoice_lines__invoice=inv).distinct()


def on_invoice_changed(sender, invoice, **kw):
    """Customer invoices and credit notes update the invoiced quantities."""
    from accounting.models import Invoice

    if invoice.kind not in (Invoice.OUT_INVOICE, Invoice.OUT_REFUND):
        return
    if invoice.kind == Invoice.OUT_REFUND and invoice.reversed_of_id:
        originals = list(invoice.reversed_of.lines.prefetch_related("sale_lines"))
        for il in invoice.lines.all():
            if il.sale_lines.exists():
                continue
            src = next((o for o in originals if o.product_id == il.product_id
                        and o.description == il.description), None)
            if src is not None:
                for sl in src.sale_lines.all():
                    sl.invoice_lines.add(il)
    for so in orders_for_invoice(invoice):
        refresh_invoiced(so)


# ---------------------------------------------------------------------------
# For the CRM and dashboards
# ---------------------------------------------------------------------------
def customer_sales_summary(company, customer):
    """Entry point for the CRM (signature fixed in docs/ARCHITECTURE.md)."""
    from accounting.models import Invoice

    customer = customer.commercial_partner
    since = timezone.localdate() - timedelta(days=365)
    orders = SaleOrder.objects.for_company(company).filter(
        customer=customer, state__in=[SaleOrder.SALE, SaleOrder.DONE])
    last = orders.order_by("-date_order").values_list("date_order", flat=True).first()
    revenue = ZERO
    for inv in Invoice.objects.for_company(company).filter(
            partner=customer, state=Invoice.POSTED, invoice_date__gte=since,
            kind__in=[Invoice.OUT_INVOICE, Invoice.OUT_REFUND]):
        sign = -1 if inv.kind == Invoice.OUT_REFUND else 1
        revenue += sign * (inv.amount_untaxed * inv.rate).quantize(Decimal("0.01"))
    qty = defaultdict(Decimal)
    for ln in SaleLine.objects.filter(order__in=orders.filter(date_order__gte=since)) \
            .select_related("product"):
        qty[ln.product] += ln.qty_delivered or ln.quantity
    top = sorted(qty.items(), key=lambda kv: -kv[1])[:5]
    return {"last_order_date": last, "revenue_12m": revenue,
            "orders_12m": orders.filter(date_order__gte=since).count(), "top_products": top}
