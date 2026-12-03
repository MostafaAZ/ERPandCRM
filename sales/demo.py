"""Fictional sales demo data: two price lists, customer terms (one customer
on credit hold, one near its credit limit), and orders in every state: paid,
invoiced and overdue, partly returned, waiting for delivery, waiting for
approval, and open quotations. Everything goes through the services."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from accounting.models import Journal, PaymentTerm
from contacts.models import Partner
from core.models import User
from inventory.models import MoveLine, Picking
from products.models import Product, ProductCategory

from . import services as S
from .models import CustomerTerms, Pricelist, PricelistItem, SaleOrder


def _user(local):
    return User.objects.filter(email=f"{local}@demo.example").first()


def _deliver(so, user):
    from inventory import services as I

    p = Picking.objects.filter(moves__sale_line__order=so, kind=Picking.DELIVERY,
                               state=Picking.READY).first()
    if p is None:
        return None
    p.cold_chain_checked = True
    p.save(update_fields=["cold_chain_checked"])
    return I.validate_picking(user, p)


def _invoice_past_deliveries(company, user, bank, today):
    """The inventory demo ships a year of sales without orders; invoice them
    at their delivery date (paid after 30 days, except the last two months)."""
    from accounting import services as A
    from accounting.models import Invoice

    for p in Picking.objects.for_company(company).filter(
            kind=Picking.DELIVERY, state=Picking.DONE, origin="Demo sale").select_related(
            "partner").order_by("done_at"):
        when = timezone.localdate(p.done_at)
        rows = []
        for m in p.moves.filter(state="done").select_related("product"):
            lots = "; ".join(f"{ml.lot.name} exp. {ml.lot.expiry_date:%m/%Y} × {ml.quantity:g}"
                             for ml in m.lines.select_related("lot") if ml.lot)
            rows.append({"product": m.product, "description": m.product.name,
                         "quantity": m.quantity, "price_unit": m.product.list_price,
                         "lot_info": lots})
        if not rows or p.partner is None:
            continue
        inv = A.create_invoice(company, Invoice.OUT_INVOICE, p.partner, rows, user=user,
                               invoice_date=when, origin=p.name)
        A.post_invoice(user, inv)
        if bank and (today - when).days > 60:
            A.register_payment(user, [inv], bank, date=when + timedelta(days=30),
                               ref=f"Payment {inv.name}")


def seed(company, stdout):
    if Pricelist.objects.for_company(company).exists():
        return
    from accounting import services as A
    from inventory import services as I

    rep, rep2, fin, wh = (_user("sales"), _user("sales2"), _user("finance"),
                          _user("warehouse"))
    if rep is None or wh is None:
        return
    today = timezone.localdate()
    products = {p.sku: p for p in Product.objects.for_company(company)}
    feed = ProductCategory.objects.filter(name="Feed additives", parent=None).first()
    dist = Pricelist.objects.create(company=company, name="Distributors",
                                    currency=company.currency,
                                    notes="Wholesalers and sub-distributors")
    PricelistItem.objects.create(pricelist=dist, value=8)
    if feed:
        PricelistItem.objects.create(pricelist=dist, category=feed, min_qty=500, value=12)
    key = Pricelist.objects.create(company=company, name="Integrated poultry groups",
                                   currency=company.currency)
    PricelistItem.objects.create(pricelist=key, value=5)
    if "VAC-ND-1000" in products:
        PricelistItem.objects.create(pricelist=key, product=products["VAC-ND-1000"],
                                     min_qty=20, kind=PricelistItem.FIXED, value=395)

    terms30 = PaymentTerm.objects.for_company(company).filter(name__icontains="30").first()
    customers = [c for c in Partner.objects.for_company(company).filter(
        is_customer=True, parent=None, is_active=True).select_related("region")
        if c.can_buy_regulated()]
    if len(customers) < 4:
        return
    cold = [c for c in customers if c.cold_chain_capable]
    big, mid, small, held = customers[0], customers[1], customers[2], customers[3]
    CustomerTerms.objects.create(company=company, partner=big, pricelist=key,
                                 payment_term=terms30, credit_limit=Decimal("400000"),
                                 min_shelf_life_days=180)
    mid_terms = CustomerTerms.objects.create(company=company, partner=mid, pricelist=dist,
                                             payment_term=terms30)
    CustomerTerms.objects.create(company=company, partner=held, on_hold=True,
                                 hold_reason="Two invoices more than 90 days overdue (demo)")
    bank = Journal.objects.for_company(company).filter(kind=Journal.BANK).first()

    def order(customer, lines, user=rep, **kw):
        rows = [{"product": products[sku], "quantity": q, **extra} for sku, q, extra in lines
                if sku in products]
        return S.create_order(company, customer, rows, user=user, **kw) if rows else None

    _invoice_past_deliveries(company, fin, bank, today)
    n = 0
    # 1. Delivered, invoiced 40 days ago and paid.
    vac_buyer = cold[0] if cold else big
    so = order(vac_buyer, [("VAC-ND-1000", 30, {}), ("FAD-VIT-1KG", 60, {})],
               date_order=today - timedelta(days=45))
    if so:
        S.confirm_order(rep, so)
        _deliver(so, wh)
        inv = S.create_invoice(fin, so, invoice_date=today - timedelta(days=40))
        A.post_invoice(fin, inv)
        if bank:
            A.register_payment(fin, [inv], bank, date=today - timedelta(days=8),
                               ref="Bank transfer (demo)")
        n += 1
    # 2. Delivered and invoiced, now overdue.
    so = order(mid, [("ANT-OXY-100", 80, {}), ("FAD-VIT-1KG", 40, {})], user=rep2,
               date_order=today - timedelta(days=50), salesperson=rep2)
    if so:
        S.confirm_order(rep2, so)
        _deliver(so, wh)
        inv = S.create_invoice(fin, so, invoice_date=today - timedelta(days=48))
        A.post_invoice(fin, inv)
        n += 1
    # 3. Delivered, invoiced, then partly returned (damaged in transit).
    so = order(small, [("DIS-GLU-5L", 20, {}), ("FAD-TOX-25", 200, {})])
    if so:
        S.confirm_order(rep, so)
        delivery = _deliver(so, wh)
        inv = S.create_invoice(fin, so)
        A.post_invoice(fin, inv)
        ml = MoveLine.objects.filter(move__picking=delivery,
                                     product__sku="DIS-GLU-5L").first()
        if ml:
            ret = I.create_return(wh, delivery, [(ml, Decimal(3))],
                                  origin=f"{delivery.name}: damaged in transit (demo)")
            I.validate_picking(wh, ret)
        n += 1
    # 4. Confirmed, waiting for delivery.
    so = order(big, [("FAD-TOX-25", 600, {}), ("FAD-VIT-1KG", 120, {})],
               commitment_date=today + timedelta(days=3))
    if so:
        S.confirm_order(rep, so)
        n += 1
    # 5. Waiting for approval: a deep discount, and the customer's credit limit
    # (set just above what it owes now) would be exceeded.
    owed = S.credit_exposure(company, mid)
    mid_terms.credit_limit = ((owed + 5000) / 1000).quantize(Decimal(1)) * 1000
    mid_terms.save(update_fields=["credit_limit"])
    so = order(mid, [("ANT-OXY-100", 100, {"discount": Decimal(18)})], user=rep2,
               salesperson=rep2, origin="Price match request (demo)")
    if so:
        S.confirm_order(rep2, so)
        n += 1
    # 6. Open quotations, one already sent and expired.
    so = order(big, [("VAC-FMD-50", 1500, {}), ("VAC-IB-1000", 10, {})],
               origin="CRM opportunity (demo)")
    if so:
        n += 1
    so = order(vac_buyer, [("ANT-ENR-1L", 15, {})], date_order=today - timedelta(days=40))
    if so:
        S.mark_sent(rep, so)
        n += 1
    approve = SaleOrder.objects.for_company(company).filter(
        state=SaleOrder.TO_APPROVE).count()
    stdout.write(f"Sales: 2 price lists, 3 customer terms, {n} orders and quotations "
                 f"({approve} waiting for approval).")
