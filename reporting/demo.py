"""Fictional demo data for the management reports: an earlier forecast for
months that are now complete (forecast accuracy), a damaged-goods write-off
approved and disposed, and near-expiry offers to existing customers
(recovered value). Runs after every other app's demo."""
import random
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner
from core.models import User


def _user(local):
    return User.objects.filter(email=f"{local}@demo.example").first()


def _earlier_forecast(company, rng):
    from planning.models import Forecast, ForecastLine, ForecastProduct
    from planning.services import add_months, demand_history

    latest = Forecast.objects.for_company(company).order_by("-created_at").first()
    if latest is None or Forecast.objects.for_company(company).filter(
            notes__startswith="Earlier forecast").exists():
        return 0
    this_month = timezone.localdate().replace(day=1)
    start = add_months(this_month, -6)
    old = Forecast.objects.create(
        company=company, name=f"{latest.name}-PREV", created_by=latest.created_by,
        created_at=timezone.now() - timedelta(days=200), horizon_months=6,
        start_period=start, category=latest.category,
        notes="Earlier forecast (demo), for forecast accuracy")
    hist = demand_history(company)
    n = 0
    for fp in latest.products.all():
        nfp = ForecastProduct.objects.create(
            forecast=old, product=fp.product, region=fp.region, method=fp.method,
            history_months=max(0, fp.history_months - 6), mape=fp.mape,
            low_confidence=fp.low_confidence, insufficient_history=fp.insufficient_history,
            manual_reason=fp.manual_reason)
        actual = hist.get((fp.product_id, fp.region_id), {})
        for i in range(6):
            period = add_months(start, i)
            qty = Decimal(actual.get(period) or 0) * Decimal(str(rng.uniform(0.8, 1.3)))
            ForecastLine.objects.create(forecast_product=nfp, period=period,
                                        quantity=qty.quantize(Decimal("0.01")))
            n += 1
    return n


def _write_off(company, gm, qa, inv):
    from inventory import services as I
    from inventory.models import Location, Quant, Scrap

    if Scrap.objects.for_company(company).filter(notes__contains="(demo, disposed)").exists():
        return None
    q = Quant.objects.filter(company=company, quantity__gt=10, lot__isnull=False,
                             location__usage=Location.INTERNAL,
                             location__is_quarantine=False,
                             product__sku="DIS-GLU-5L").select_related("lot", "product").first()
    if q is None:
        return None
    s = I.request_scrap(inv, company, q.product, Decimal(6), q.location, lot=q.lot,
                        reason=I._reason("write-off", "damaged", "Damaged"),
                        notes="Drums crushed during unloading (demo, disposed)")
    I.approve_scrap(gm, s)
    I.approve_scrap(qa, s)
    s.refresh_from_db()
    I.record_disposal(inv, s, timezone.localdate() - timedelta(days=12), Decimal("850"),
                      "DISP-DEMO-0142")
    Scrap.objects.filter(pk=s.pk).update(requested_at=timezone.now() - timedelta(days=20))
    return s


def _offers(company, rep):
    from inventory import services as I
    from inventory.models import NearExpiryOffer

    if NearExpiryOffer.objects.for_company(company).exists():
        return 0
    customers = list(Partner.objects.for_company(company).filter(
        is_customer=True, parent=None, is_active=True))
    n = 0
    for lot in I.near_expiry_lots(company)[:3]:
        takers = [c for c in customers if not lot.product.sale_blockers(
            c, expiry_date=lot.expiry_date)]
        if not takers:
            continue
        qty = max(Decimal(1), (lot.qty_sellable / 4).quantize(Decimal(1)))
        outcome = NearExpiryOffer.ACCEPTED if n == 0 else NearExpiryOffer.DECLINED
        offer = I.record_offer(rep, lot, takers[0], qty, outcome=outcome,
                               note="Offered at list price (demo)",
                               unit_price=lot.product.list_price)
        NearExpiryOffer.objects.filter(pk=offer.pk).update(
            offered_at=timezone.now() - timedelta(days=10 + n * 5))
        n += 1
    return n


def seed(company, stdout):
    gm, qa, inv, rep = _user("gm"), _user("qa"), _user("inventory"), _user("sales")
    if not (gm and qa and inv and rep):
        return
    rng = random.Random(11)
    lines = _earlier_forecast(company, rng)
    scrap = _write_off(company, gm, qa, inv)
    offers = _offers(company, rep)
    stdout.write(f"Reporting: earlier forecast ({lines} monthly lines), "
                 f"{'1 disposed write-off' if scrap else 'no extra write-off'}, "
                 f"{offers} near-expiry offer(s).")
