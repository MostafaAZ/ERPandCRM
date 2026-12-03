"""Fictional purchase demo data: vendor price lists in the vendors'
currencies, a late import order in EUR with its permit about to expire, a
large order waiting for the General Manager, an open RFQ and a local order
that was received and billed."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner
from core.models import Currency, ExchangeRate, User
from products.models import Product

from . import services as S
from .models import PurchaseOrder, VendorPrice

# vendor country: (currency, MOQ factor, order multiple, lead time days)
TERMS = {"DE": ("EUR", 2, 50, 45), "ES": ("EUR", 3, 100, 40), "CN": ("USD", 4, 500, 60),
         "EG": ("EGP", 1, 10, 7)}
# Approximate past rates, so orders and bills dated in the past convert.
RATES = {"USD": (Decimal("47.20"), Decimal("48.50")), "EUR": (Decimal("50.90"),
                                                              Decimal("52.80"))}


def _user(local):
    return User.objects.filter(email=f"{local}@demo.example").first()


def _rates(company):
    today = timezone.localdate()
    for code, (old, new) in RATES.items():
        cur = Currency.objects.filter(code=code).first()
        if cur is None:
            continue
        for m in range(24, 0, -1):  # one rate a month, drifting towards today's
            rate = (old + (new - old) * (24 - m) / 24).quantize(Decimal("0.0001"))
            ExchangeRate.objects.get_or_create(company=company, currency=cur,
                                               date=today - timedelta(days=30 * m),
                                               defaults={"rate": rate})


def seed(company, stdout):
    if VendorPrice.objects.for_company(company).exists():
        return
    from accounting import services as A
    from inventory import services as I
    from inventory.models import Picking, Warehouse

    _rates(company)
    buyer, wh_user, qa, acc = (_user("procurement"), _user("warehouse"), _user("qa"),
                               _user("accountant"))
    today = timezone.localdate()
    products = {p.sku: p for p in Product.objects.for_company(company).filter(
        product_type="goods").select_related("manufacturer__country")}
    for p in products.values():
        vendor = p.manufacturer
        if vendor is None or vendor.country is None:
            continue
        code, moq, mult, lead = TERMS.get(vendor.country.code, TERMS["EG"])
        cur = Currency.objects.get(code=code)
        rate = Decimal(1) if cur == company.currency else RATES[code][1]
        VendorPrice.objects.create(
            company=company, vendor=vendor, product=p, vendor_code=f"V-{p.sku}",
            price=(p.standard_cost / rate).quantize(Decimal("0.01")), currency=cur,
            min_qty=mult * moq, order_multiple=mult, lead_time_days=lead)
    # A second, dearer but faster local source for the mycotoxin binder.
    local = Partner.objects.for_company(company).filter(is_vendor=True,
                                                        country__code="EG").first()
    tox = products.get("FAD-TOX-25")
    if local and tox:
        VendorPrice.objects.create(company=company, vendor=local, product=tox,
                                   price=tox.standard_cost * Decimal("1.25"),
                                   currency=company.currency, min_qty=200, order_multiple=50,
                                   lead_time_days=10, priority=20)
    main = Warehouse.objects.for_company(company).order_by("pk").first()
    if main is None or buyer is None:
        return
    n = 0

    # A late import order in EUR; its permit expires in three weeks.
    nd = products.get("VAC-ND-1000")
    if nd and nd.manufacturer:
        po = S.create_rfq(company, nd.manufacturer, [{"product": nd, "quantity": 400}],
                          user=buyer, warehouse=main, date_order=today - timedelta(days=60),
                          incoterm="CIP", incoterm_place="Cairo International Airport",
                          shipping_mode="air", port_of_entry="Cairo Airport Cargo",
                          import_permit_no="IP-DEMO-0001",
                          import_permit_expiry=today + timedelta(days=21))
        S.confirm_order(buyer, po)
        n += 1

    # A tender-sized vaccine order above the approval threshold.
    fmd = products.get("VAC-FMD-50")
    if fmd and fmd.manufacturer:
        po = S.create_rfq(company, fmd.manufacturer, [{"product": fmd, "quantity": 12000}],
                          user=buyer, warehouse=main,
                          origin="Vaccination campaign tender (fictional)", incoterm="CIP",
                          incoterm_place="Cairo International Airport", shipping_mode="air",
                          import_permit_no="IP-DEMO-0002",
                          import_permit_expiry=today + timedelta(days=150))
        S.confirm_order(buyer, po)
        n += 1

    # An RFQ sent to the Chinese supplier, by sea.
    vit = products.get("FAD-VIT-1KG")
    if vit and vit.manufacturer:
        po = S.create_rfq(company, vit.manufacturer, [{"product": vit, "quantity": 2000}],
                          user=buyer, warehouse=main, incoterm="CIF",
                          incoterm_place="Alexandria Port", shipping_mode="sea",
                          port_of_entry="Alexandria Port")
        S.mark_sent(buyer, po)
        n += 1

    # A local order, received, released by QA and billed.
    glu = products.get("DIS-GLU-5L")
    if glu and glu.manufacturer:
        po = S.create_rfq(company, glu.manufacturer, [{"product": glu, "quantity": 120}],
                          user=buyer, warehouse=main, date_order=today - timedelta(days=12),
                          payment_term=None)
        S.confirm_order(buyer, po)
        receipt = Picking.objects.get(moves__purchase_line__order=po, state=Picking.READY)
        I.set_receipt_lots(receipt.moves.get(), [{
            "lot_name": f"GLU{today:%y%m}D", "quantity": 120,
            "expiry_date": today + timedelta(days=700),
            "manufacture_date": today - timedelta(days=20)}])
        I.validate_picking(wh_user, receipt)
        for qc in receipt.quality_checks.all():
            I.inspect(qa, qc, approved=qc.quantity, rejected=0)
        bill = S.create_bill(acc, po, ref="CVP-2291")
        A.post_invoice(acc, bill)
        n += 1
    approve = PurchaseOrder.objects.for_company(company).filter(
        state=PurchaseOrder.TO_APPROVE).count()
    stdout.write(f"Purchase: {VendorPrice.objects.for_company(company).count()} vendor prices, "
                 f"{n} orders ({approve} waiting for approval).")
