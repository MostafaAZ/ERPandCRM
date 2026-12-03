"""Fictional inventory demo data: two warehouses, lots with a spread of
expiry dates (some near expiry, one expired), a year of deliveries for the
sales history, an open quality check, a pending write-off and a scheduled
count. Everything goes through the services, so stock, valuation and
alerts stay consistent."""
import random
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner
from core.models import Region, User
from products.models import Product

from . import services as S
from .models import MoveLine, Picking, Quant, StockMove, ValuationLayer, Warehouse

# sku: [(lot suffix, days to expiry, quantity, days since receipt)]
LOTS = {
    "VAC-ND-1000": [("A", 75, 60, 300), ("B", 260, 220, 120), ("C", 470, 300, 20)],
    "VAC-IB-1000": [("A", 140, 90, 330), ("B", 400, 200, 60)],
    "VAC-FMD-50": [("A", 50, 900, 290), ("B", 300, 2500, 45)],
    "ANT-OXY-100": [("A", 160, 400, 600), ("B", 700, 1200, 90)],
    "ANT-ENR-1L": [("A", 25, 40, 650), ("B", 500, 350, 75)],
    "APR-IVM-50": [("A", 900, 800, 30)],
    "FAD-VIT-1KG": [("A", 120, 500, 500), ("B", 600, 1500, 40)],
    "FAD-TOX-25": [("A", 330, 4000, 150)],
    "DIS-GLU-5L": [("A", 400, 300, 100)],
}
MONTHLY = {"VAC-ND-1000": 25, "VAC-IB-1000": 15, "VAC-FMD-50": 160, "ANT-OXY-100": 70,
           "ANT-ENR-1L": 25, "APR-IVM-50": 60, "FAD-VIT-1KG": 110, "FAD-TOX-25": 280,
           "DIS-GLU-5L": 20}


def _user(local):
    return User.objects.filter(email=f"{local}@demo.example").first()


def _backdate_picking(picking, when):
    Picking.objects.filter(pk=picking.pk).update(done_at=when, scheduled_date=when.date())
    StockMove.objects.filter(picking=picking).update(date=when)
    MoveLine.objects.filter(move__picking=picking).update(date=when)
    ValuationLayer.objects.filter(move__picking=picking).update(date=when)


def seed(company, stdout):
    if Warehouse.objects.for_company(company).exists():
        return
    rng = random.Random(7)
    now, today = timezone.now(), timezone.localdate()
    wh_user, qa, inv = _user("warehouse"), _user("qa"), _user("inventory")
    main = S.create_warehouse(company, "Cairo Central Warehouse", "CAI", inv,
                              address="Industrial Zone, 10th of Ramadan (fictional)",
                              region=Region.objects.filter(name="Cairo").first(), frozen=True)
    alex = S.create_warehouse(company, "Alexandria Depot", "ALX", inv,
                              address="Borg El Arab (fictional)",
                              region=Region.objects.filter(name="Alexandria").first())
    products = {p.sku: p for p in Product.objects.for_company(company)}
    vendors = list(Partner.objects.for_company(company).filter(is_vendor=True))
    customers = list(Partner.objects.for_company(company).filter(is_customer=True, parent=None))
    expired_lot = None

    # Receipts, released by QA, back-dated to their arrival.
    for sku, lots in LOTS.items():
        product = products.get(sku)
        if product is None:
            continue
        vendor = product.manufacturer or rng.choice(vendors)
        for suffix, days, qty, age in lots:
            arrived = now - timedelta(days=age)
            expiry = today + timedelta(days=days)
            receipt = S.create_picking(company, Picking.RECEIPT, main,
                                       [{"product": product, "quantity": qty,
                                         "price_unit": product.standard_cost}],
                                       user=wh_user, partner=vendor, origin="Opening stock")
            move = receipt.moves.get()
            S.set_receipt_lots(move, [{
                "lot_name": f"{sku.split('-')[1]}{arrived:%y%m}{suffix}", "quantity": qty,
                "expiry_date": expiry,
                "manufacture_date": max(arrived.date() - timedelta(days=30),
                                        expiry - timedelta(days=product.shelf_life_days or 730))}])
            S.validate_picking(wh_user, receipt)
            for qc in receipt.quality_checks.all():
                S.inspect(qa, qc, approved=qc.quantity, rejected=0)
            _backdate_picking(receipt, arrived)
            Quant.objects.filter(product=product, lot=move.lines.first().lot).update(
                in_date=arrived)
            if sku == "ANT-ENR-1L" and suffix == "A":
                expired_lot = move.lines.first().lot

    # Move some ambient stock to Alexandria.
    for sku, qty in [("ANT-OXY-100", 300), ("FAD-TOX-25", 1000), ("FAD-VIT-1KG", 300)]:
        product = products.get(sku)
        if product is None:
            continue
        p = S.create_picking(company, Picking.INTERNAL, main,
                             [{"product": product, "quantity": qty}], user=wh_user,
                             location_src=main.stock_location, location_dest=alex.stock_location,
                             origin="Replenish Alexandria")
        S.validate_picking(wh_user, p)

    # A year of deliveries for the sales history (oldest first).
    for months_ago in range(11, -1, -1):
        when = now - timedelta(days=months_ago * 30 + 5)
        for sku, monthly in MONTHLY.items():
            product = products.get(sku)
            if product is None:
                continue
            buyers = [c for c in customers if c.cold_chain_capable or not product.is_cold_chain]
            customer = rng.choice(buyers)
            qty = Decimal(max(1, int(monthly * rng.uniform(0.6, 1.3))))
            if S.available_to_sell(company, product, main.view_location) < qty:
                continue
            d = S.create_picking(company, Picking.DELIVERY, main,
                                 [{"product": product, "quantity": qty,
                                   "price_unit": product.list_price}],
                                 user=wh_user, partner=customer, origin="Demo sale")
            if d.needs_cold_chain_check:
                d.cold_chain_checked = True
                d.save(update_fields=["cold_chain_checked"])
            S.validate_picking(wh_user, d)
            _backdate_picking(d, when)

    # Let a lot expire on the shelf and ask to write it off.
    if expired_lot:
        expired_lot.expiry_date = today - timedelta(days=6)
        expired_lot.save(update_fields=["expiry_date"])
        q = Quant.objects.filter(lot=expired_lot, quantity__gt=0).first()
        if q:
            S.request_scrap(inv, company, expired_lot.product, q.available, q.location,
                            lot=expired_lot,
                            reason=S._reason("write-off", "expired", "Expired"),
                            notes="Expired on the shelf (demo).")

    # A cold-chain receipt still waiting in quarantine.
    vac = products.get("VAC-ND-1000")
    if vac:
        r = S.create_picking(company, Picking.RECEIPT, main,
                             [{"product": vac, "quantity": 150, "price_unit": vac.standard_cost}],
                             user=wh_user, partner=vac.manufacturer, origin="Demo receipt")
        S.set_receipt_lots(r.moves.get(), [{"lot_name": f"ND{today:%y%m}Q", "quantity": 150,
                                            "expiry_date": today + timedelta(days=520),
                                            "manufacture_date": today - timedelta(days=15)}])
        S.validate_picking(wh_user, r)

    # A cycle count of the cold room, assigned to the warehouse officer.
    if wh_user:
        S.schedule_count(inv, company, warehouse=main, assigned_to=wh_user,
                         scope="location", location=main.cold_location,
                         scheduled_date=today + timedelta(days=3))

    out = S.run_expiry_scan(company)
    stdout.write(f"Inventory: 2 warehouses, {len(LOTS)} products stocked, "
                 f"{out['near_expiry']} near-expiry lot(s).")
