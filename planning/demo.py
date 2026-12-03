"""Fictional planning demo data: a second year of monthly sales history (as
if imported from the previous system) with a seasonal pattern, a forecast
built from it plus the ERP's deliveries, and a purchase plan waiting for the
General Manager."""
import random
from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner
from core.models import User
from products.models import Product

from . import services as S
from .models import HistoryImport, SalesHistory

# Same monthly averages as the inventory demo's deliveries.
MONTHLY = {"VAC-ND-1000": 25, "VAC-IB-1000": 15, "VAC-FMD-50": 160, "ANT-OXY-100": 70,
           "ANT-ENR-1L": 25, "APR-IVM-50": 60, "FAD-VIT-1KG": 110, "FAD-TOX-25": 280,
           "DIS-GLU-5L": 20}
# Busier in spring and late summer (fictional seasonality), by calendar month.
SEASON = [0.8, 0.9, 1.2, 1.3, 1.1, 0.9, 0.9, 1.1, 1.2, 1.0, 0.8, 0.8]


def _user(local):
    return User.objects.filter(email=f"{local}@demo.example").first()


def seed(company, stdout):
    if SalesHistory.objects.for_company(company).exists():
        return
    buyer = _user("procurement")
    if buyer is None:
        return
    rng = random.Random(11)
    products = {p.sku: p for p in Product.objects.for_company(company)}
    customers = list(Partner.objects.for_company(company).filter(
        is_customer=True, parent=None, region__isnull=False))
    first = S.add_months(timezone.localdate().replace(day=1), -24)
    imp = HistoryImport.objects.create(
        company=company, file_name="previous-system-sales.xlsx (demo)", uploaded_by=buyer,
        state=HistoryImport.IMPORTED)
    rows = []
    for i in range(12):  # the year before the inventory demo's deliveries
        period = S.add_months(first, i)
        for sku, monthly in MONTHLY.items():
            product = products.get(sku)
            if product is None or not customers:
                continue
            for _ in range(2):
                c = rng.choice(customers)
                qty = Decimal(max(1, int(monthly / 2 * SEASON[period.month - 1]
                                         * rng.uniform(0.8, 1.2))))
                rows.append(SalesHistory(
                    company=company, period=period, region=c.region, customer=c,
                    customer_name=c.name, product=product, quantity=qty,
                    amount=qty * product.list_price, order_ref=f"OLD-{period:%y%m}-{len(rows)}",
                    source=imp))
    SalesHistory.objects.bulk_create(rows)
    imp.rows_total = imp.rows_accepted = len(rows)
    imp.save(update_fields=["rows_total", "rows_accepted"])
    fc = S.generate_forecast(company, buyer, horizon=6)
    plan = S.build_plan(buyer, fc, f"Next {fc.horizon_months} months")
    S.submit_plan(buyer, plan)
    stdout.write(f"Planning: {len(rows)} history rows, forecast {fc} "
                 f"({fc.products.count()} lines), plan {plan} submitted.")
