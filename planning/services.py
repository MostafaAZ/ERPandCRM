"""Sales-history import, demand forecast and purchase plan (adapted from the
Theis prototype, use cases 23 to 26)."""
import csv
import io
import math
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from contacts.models import Partner
from core.models import Region, Sequence
from core.rules import rule, rule_int
from core.services import audit, exchange_rate, notify, notify_roles
from products.models import Product

from . import forecasting
from .models import (Forecast, ForecastLine, ForecastProduct, HistoryImport, PurchasePlan,
                     PurchasePlanLine, SalesHistory)

ZERO = Decimal(0)

# ---------------------------------------------------------------------------
# Sales-history import (FR-41, FR-42)
# ---------------------------------------------------------------------------
HEADER_ALIASES = {
    "order_ref": ["order number", "order no", "order", "order reference", "so number"],
    "region": ["area", "region", "governorate", "zone", "state"],
    "customer": ["customer", "customer name", "client", "partner"],
    "product": ["product", "product name", "item", "sku", "product code",
                "internal reference"],
    "quantity": ["quantity", "qty", "units", "quantity delivered", "delivered quantity"],
    "price": ["price", "unit price", "sale price"],
    "total": ["total", "subtotal", "amount", "untaxed amount"],
    "month": ["month"],
    "year": ["year"],
    "date": ["date", "order date", "invoice date", "delivery date"],
}
REQUIRED = ["product", "quantity"]
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def read_table(uploaded):
    name = uploaded.name.lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        ws = load_workbook(uploaded, read_only=True, data_only=True).active
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return [], []
        headers = [str(h or "").strip() for h in rows[0]]
        return headers, [dict(zip(headers, r)) for r in rows[1:]
                         if any(c not in (None, "") for c in r)]
    if name.endswith(".csv"):
        text = uploaded.read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        headers = [h.strip() for h in (reader.fieldnames or [])]
        return headers, [{(k or "").strip(): v for k, v in r.items()} for r in reader]
    raise ValidationError("Upload an Excel (.xlsx) or CSV file.")


def map_columns(headers):
    lookup = {h.lower().strip(): h for h in headers}
    out = {}
    for field, aliases in HEADER_ALIASES.items():
        for a in aliases:
            if a in lookup:
                out[field] = lookup[a]
                break
    return out


def _norm(text):
    return re.sub(r"[^a-z0-9؀-ۿ]", "", str(text or "").lower().replace("&", "and"))


def region_index(country):
    idx = {}
    for r in Region.objects.filter(country=country, is_active=True):
        idx[_norm(r.name)] = r
        if r.name_ar:
            idx[_norm(r.name_ar)] = r
        for a in (r.aliases or "").split("|"):
            if a.strip():
                idx[_norm(a)] = r
    return idx


def find_product(value, by_sku, by_name):
    v = str(value or "").strip()
    if not v:
        return None
    if v.upper() in by_sku:
        return by_sku[v.upper()]
    m = re.match(r"^\[(.+?)\]", v)  # "[SKU] Name"
    if m and m.group(1).upper() in by_sku:
        return by_sku[m.group(1).upper()]
    return by_name.get(v.lower())


def _num(v):
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).replace(",", "").strip())
    except InvalidOperation:
        return None


def _date(v):
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d", "%b %Y",
                "%Y-%m", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _period(row, cols):
    if "month" in cols and "year" in cols:
        m, y = row.get(cols["month"]), row.get(cols["year"])
        try:
            month = MONTHS.get(str(m).strip()[:3].lower()) or int(float(m))
            return date(int(float(y)), month, 1)
        except (TypeError, ValueError):
            return None
    if "date" in cols:
        d = _date(row.get(cols["date"]))
        return d.replace(day=1) if d else None
    return None


@transaction.atomic
def stage_import(company, user, uploaded):
    """Check a sales-history file and keep the valid rows until the user
    confirms. Nothing is written to the history before that."""
    headers, rows = read_table(uploaded)
    cols = map_columns(headers)
    missing = [c for c in REQUIRED if c not in cols]
    if not (("month" in cols and "year" in cols) or "date" in cols):
        missing.append("date (or month and year)")
    if missing:
        raise ValidationError("Required column missing: " + ", ".join(missing))
    prods = list(Product.objects.for_company(company))
    by_sku = {p.sku.upper(): p for p in prods}
    by_name = {p.name.lower(): p for p in prods}
    regions = region_index(company.country)
    staged, msgs = [], []
    accepted = corrected = rejected = 0
    for i, row in enumerate(rows, start=2):
        product = find_product(row.get(cols["product"]), by_sku, by_name)
        qty = _num(row.get(cols["quantity"]))
        period = _period(row, cols)
        problem = None
        if product is None:
            problem = f"unknown product '{row.get(cols['product'])}'"
        elif qty is None:
            problem = "missing quantity"
        elif period is None:
            problem = "missing or invalid date"
        if problem:
            rejected += 1
            msgs.append(f"Row {i}: rejected – {problem}.")
            continue
        raw_region = str(row.get(cols["region"]) or "").strip() if "region" in cols else ""
        region = regions.get(_norm(raw_region)) if raw_region else None
        price = _num(row.get(cols["price"])) if "price" in cols else None
        total = _num(row.get(cols["total"])) if "total" in cols else None
        if total is None:
            total = (price if price is not None else product.list_price) * qty
        fixed = bool(region and region.name != raw_region)
        corrected += fixed
        accepted += 1
        staged.append({"row": i, "product": product.pk, "quantity": str(qty),
                       "period": period.isoformat(), "raw_region": raw_region,
                       "region": region.pk if region else None,
                       "customer": str(row.get(cols["customer"]) or "").strip()
                       if "customer" in cols else "",
                       "order_ref": str(row.get(cols["order_ref"]) or "")[:60]
                       if "order_ref" in cols else "", "total": str(total)})
    imp = HistoryImport.objects.create(
        company=company, file_name=uploaded.name[:200], uploaded_by=user,
        rows_total=len(rows), rows_accepted=accepted, rows_corrected=corrected,
        rows_rejected=rejected, messages=msgs[:300], staged_rows=staged)
    return imp


def unknown_regions(imp):
    return sorted({r["raw_region"] for r in imp.staged_rows
                   if r["raw_region"] and not r.get("region")})


@transaction.atomic
def confirm_import(user, imp, region_map=None):
    """Write the staged rows. ``region_map`` maps unknown spellings to a
    region; each mapping is saved as an alias for next time."""
    if imp.state != HistoryImport.PREVIEW:
        raise ValidationError("This import has already been processed.")
    region_map = {k: v for k, v in (region_map or {}).items() if v}
    for raw, region in region_map.items():
        aliases = [a for a in (region.aliases or "").split("|") if a]
        if raw not in aliases:
            region.aliases = "|".join(aliases + [raw])[:255]
            region.save(update_fields=["aliases"])
    missing = [r for r in unknown_regions(imp) if r not in region_map]
    if missing:
        raise ValidationError("Map every unrecognised region first: " + ", ".join(missing))
    company = imp.company
    customers = {p.name.lower(): p for p in Partner.objects.for_company(company).filter(
        parent=None)}
    objs = []
    for r in imp.staged_rows:
        region_id = r.get("region") or (region_map[r["raw_region"]].pk
                                        if r["raw_region"] else None)
        cust = customers.get(r["customer"].lower()) if r["customer"] else None
        objs.append(SalesHistory(
            company=company, period=date.fromisoformat(r["period"]), region_id=region_id,
            customer=cust, customer_name=r["customer"][:160], product_id=r["product"],
            quantity=Decimal(r["quantity"]), amount=Decimal(r["total"]),
            order_ref=r["order_ref"], source=imp))
    SalesHistory.objects.bulk_create(objs)
    imp.state, imp.staged_rows = HistoryImport.IMPORTED, []
    imp.save(update_fields=["state", "staged_rows"])
    audit(user, "import", f"Imported {len(objs)} sales-history rows from {imp.file_name}",
          f"IMPORT-{imp.pk}", new=f"accepted={imp.rows_accepted} rejected={imp.rows_rejected}",
          company=company)
    return imp


# ---------------------------------------------------------------------------
# Demand history and forecast (FR-43, FR-44)
# ---------------------------------------------------------------------------
def add_months(d, n):
    idx = d.year * 12 + d.month - 1 + n
    return date(idx // 12, idx % 12 + 1, 1)


def months_between(a, b):
    return (b.year - a.year) * 12 + b.month - a.month


def demand_history(company, products=None):
    """``{(product_id, region_id): {period: qty}}`` from imported history and
    the ERP's own deliveries (less customer returns), by the customer's region."""
    from inventory.models import Location, MoveLine

    data = defaultdict(lambda: defaultdict(Decimal))
    qs = SalesHistory.objects.for_company(company)
    if products is not None:
        qs = qs.filter(product__in=products)
    for r in qs.values("product_id", "region_id", "period").annotate(q=Sum("quantity")):
        data[(r["product_id"], r["region_id"])][r["period"]] += r["q"]
    lines = MoveLine.objects.filter(company=company, done=True)
    if products is not None:
        lines = lines.filter(product__in=products)
    for sign, flt in ((1, {"location_dest__usage": Location.CUSTOMER}),
                      (-1, {"location_src__usage": Location.CUSTOMER})):
        for r in lines.filter(**flt).annotate(m=TruncMonth("date")).values(
                "product_id", "move__picking__partner__region_id", "m").annotate(
                q=Sum("quantity")):
            period = r["m"].date() if isinstance(r["m"], datetime) else r["m"]
            data[(r["product_id"], r["move__picking__partner__region_id"])][
                period.replace(day=1)] += sign * r["q"]
    return data


def series_for(periods, end):
    """Monthly list from the first month with sales up to ``end``."""
    if not periods:
        return []
    start = min(periods)
    n = months_between(start, end) + 1
    return [float(periods.get(add_months(start, i), 0)) for i in range(n)]


@transaction.atomic
def generate_forecast(company, user, horizon=None, category=None, products=None):
    """Forecast each product and region for the next months: seasonal
    exponential smoothing with 24+ months of history, a 6-month moving average
    with 6+, and a manual estimate otherwise."""
    horizon = horizon or rule_int("forecast_horizon_months", company)
    if products is None:
        products = Product.objects.for_company(company).filter(is_active=True,
                                                               product_type="goods")
        if category is not None:
            from django.db.models import Q
            products = products.filter(Q(category=category) | Q(category__parent=category))
    products = list(products)
    hist = demand_history(company, products)
    if not hist:
        raise ValidationError("There is no sales history yet: import it or record deliveries "
                              "first.")
    end = add_months(timezone.localdate().replace(day=1), -1)  # last complete month
    fc = Forecast.objects.create(company=company, name=Sequence.next(
        company, "forecast", prefix="FC/{year}/"), created_by=user, horizon_months=horizon,
        start_period=add_months(end, 1), category=category)
    threshold = float(rule("mape_low_confidence_pct", company))
    prods = {p.pk: p for p in products}
    for (pid, rid), periods in sorted(hist.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0)):
        if pid not in prods:
            continue
        series = series_for({k: v for k, v in periods.items() if k <= end}, end)
        method, values = forecasting.forecast(series, horizon)
        err = forecasting.backtest_mape(series)
        fp = ForecastProduct.objects.create(
            forecast=fc, product=prods[pid], region_id=rid, method=method,
            history_months=len(series), mape=None if err is None else Decimal(f"{err:.2f}"),
            low_confidence=err is not None and err > threshold,
            insufficient_history=method == ForecastProduct.MANUAL)
        ForecastLine.objects.bulk_create([
            ForecastLine(forecast_product=fp, period=add_months(fc.start_period, i),
                         quantity=Decimal(f"{max(v, 0):.2f}")) for i, v in enumerate(values)])
    audit(user, "create", f"Generated forecast {fc} ({horizon} months)", fc.name,
          company=company)
    return fc


@transaction.atomic
def set_manual_estimate(user, fp, monthly_qty, reason):
    if not reason:
        raise ValidationError("Give a reason for the manual estimate.")
    if Decimal(monthly_qty) < 0:
        raise ValidationError("The estimate cannot be negative.")
    fp.manual_reason, fp.method = reason, ForecastProduct.MANUAL
    fp.save(update_fields=["manual_reason", "method"])
    fp.lines.update(quantity=Decimal(monthly_qty))
    audit(user, "update", f"Manual estimate for {fp.product.name}: {monthly_qty}/month",
          fp.forecast.name, new=reason, company=fp.forecast.company)


def actuals(company, product, region_id, end, months=12):
    hist = demand_history(company, [product]).get((product.pk, region_id), {})
    start = add_months(end, -(months - 1))
    return [(add_months(start, i), hist.get(add_months(start, i), ZERO)) for i in range(months)]


def forecast_accuracy(company, months=6):
    """Compare earlier forecasts with what was then sold: ``[(product,
    forecast, actual, error %)]`` for months that are complete."""
    end = add_months(timezone.localdate().replace(day=1), -1)
    start = add_months(end, -(months - 1))
    hist = demand_history(company)
    out = defaultdict(lambda: [ZERO, ZERO])
    seen = set()
    for ln in ForecastLine.objects.filter(
            forecast_product__forecast__company=company, period__gte=start,
            period__lte=end).select_related("forecast_product__product").order_by(
            "-forecast_product__forecast__created_at"):
        fp = ln.forecast_product
        key = (fp.product_id, fp.region_id, ln.period)
        if key in seen:  # latest forecast for each month only
            continue
        seen.add(key)
        out[fp.product][0] += ln.quantity
        out[fp.product][1] += hist.get((fp.product_id, fp.region_id), {}).get(ln.period, ZERO)
    rows = []
    for product, (f, a) in out.items():
        err = (abs(f - a) * 100 / a).quantize(Decimal("0.1")) if a else None
        rows.append((product, f, a, err))
    return sorted(rows, key=lambda r: r[0].name)


# ---------------------------------------------------------------------------
# Purchase plan (FR-45 to FR-49)
# ---------------------------------------------------------------------------
def usable_stock(company, product, monthly_rate):
    """Stock that will sell before it reaches near expiry at the forecast rate
    (earliest expiry first). The rest is excluded (FR-46)."""
    from inventory.models import Location, Lot, Quant

    ne_days = rule_int("near_expiry_days", company)
    today = timezone.localdate()
    daily = monthly_rate / 30.4
    quants = Quant.objects.filter(company=company, product=product, quantity__gt=0,
                                  location__usage=Location.INTERNAL).select_related("lot")
    by_lot = defaultdict(Decimal)
    no_lot = ZERO
    for q in quants:
        if q.lot_id is None:
            no_lot += q.quantity - q.reserved
        elif q.lot.hold == Lot.OK:
            by_lot[q.lot] += q.quantity - q.reserved
    usable, excluded, consumed = no_lot, ZERO, 0.0
    for lot in sorted(by_lot, key=lambda lt: (lt.expiry_date or date.max, lt.pk)):
        qty = by_lot[lot]
        if qty <= 0:
            continue
        if lot.expiry_date is None:
            usable += qty
            continue
        if daily <= 0:
            excluded += qty
            continue
        deadline = max(0, (lot.expiry_date - today).days - ne_days)
        sellable = Decimal(int(max(0.0, min(float(qty), daily * deadline - consumed))))
        usable += sellable
        excluded += qty - sellable
        consumed += float(sellable)
    return usable, excluded


def plan_line_figures(company, product, monthly_forecast):
    from purchase.services import open_po_qty, preferred_price, round_to_moq

    vp = preferred_price(company, product)
    horizon = len(monthly_forecast)
    avg = sum(monthly_forecast) / horizon if horizon else 0.0
    lead = vp.lead_time_days if vp else 30
    lt_months = lead / 30.4
    window = lt_months + rule_int("coverage_months", company)
    whole = int(window)
    demand = sum(monthly_forecast[:min(whole, horizon)]) + avg * max(0, whole - horizon)
    demand += avg * (window - whole)
    safety = avg * rule_int("safety_stock_days", company) / 30.4
    usable, excluded = usable_stock(company, product, avg)
    open_po = open_po_qty(company, product)
    recommended = Decimal(max(0, math.ceil(demand + safety - float(usable) - float(open_po))))
    rounded = round_to_moq(recommended, vp) if recommended > 0 else ZERO
    surplus = rounded - recommended
    unit_cost = product.standard_cost
    if vp:
        try:
            unit_cost = vp.price * exchange_rate(company, vp.currency)
        except LookupError:
            pass
    shelf_months = (product.shelf_life_days or 730) / 30.4
    on_arrival = max(0.0, float(usable + open_po) - avg * lt_months)
    left = Decimal(max(0, math.ceil(float(rounded) + on_arrival - avg * shelf_months)))
    left = min(left, rounded)
    return dict(vendor=vp.vendor if vp else None, unit_cost=Decimal(unit_cost).quantize(
        Decimal("0.0001")), lead_time_days=lead,
        forecast_qty=Decimal(math.ceil(demand)), safety_stock=Decimal(math.ceil(safety)),
        usable_stock=usable, excluded_stock=excluded, open_po_qty=open_po,
        recommended_qty=recommended, moq=vp.min_qty if vp else Decimal(1),
        rounded_qty=rounded, moq_surplus_qty=surplus,
        moq_surplus_value=(Decimal(unit_cost) * surplus).quantize(Decimal("0.01")),
        projected_left_at_expiry=left, final_qty=rounded, at_risk=left > 0)


@transaction.atomic
def build_plan(user, forecast, period_label):
    if not forecast.products.exists():
        raise ValidationError("The forecast has no products.")
    by_product = defaultdict(lambda: [0.0] * forecast.horizon_months)
    for fp in forecast.products.prefetch_related("lines"):
        for i, ln in enumerate(fp.lines.all()):
            by_product[fp.product_id][i] += float(ln.quantity)
    company = forecast.company
    plan = PurchasePlan.objects.create(company=company, name=Sequence.next(
        company, "purchase-plan", prefix="PP/{year}/"), forecast=forecast,
        period_label=period_label, prepared_by=user)
    for product in Product.objects.filter(pk__in=by_product.keys()):
        PurchasePlanLine.objects.create(plan=plan, product=product,
                                        **plan_line_figures(company, product,
                                                            by_product[product.pk]))
    audit(user, "create", f"Built purchase plan {plan} from {forecast}", plan.name,
          company=company)
    return plan


def _editable(plan, line=None):
    if plan.state not in (PurchasePlan.DRAFT, PurchasePlan.RETURNED):
        raise ValidationError("The plan is locked.")
    if line is not None and plan.state == PurchasePlan.RETURNED and \
            line.state != PurchasePlanLine.RETURNED:
        raise ValidationError("Only lines sent back by the General Manager can be changed.")


@transaction.atomic
def override_line(user, line, final_qty, reason):
    """FR-48: a change to the recommended quantity needs a reason."""
    line.refresh_from_db()
    _editable(line.plan, line)
    final_qty = Decimal(final_qty)
    if final_qty < 0:
        raise ValidationError("The quantity cannot be negative.")
    if final_qty != line.rounded_qty and not reason:
        raise ValidationError("Give a reason for changing the recommended quantity.")
    old = line.final_qty
    line.final_qty = final_qty
    line.override_reason = reason if final_qty != line.rounded_qty else ""
    line.save(update_fields=["final_qty", "override_reason"])
    audit(user, "update", f"Plan {line.plan}: {line.product.name} {old:g} → {final_qty:g}",
          line.plan.name, old=old, new=final_qty, company=line.plan.company)


@transaction.atomic
def submit_plan(user, plan):
    _editable(plan)
    for ln in plan.lines.all():
        if ln.final_qty != ln.rounded_qty and not ln.override_reason:
            raise ValidationError(f"The change on {ln.product.name} needs a reason.")
    plan.lines.filter(state=PurchasePlanLine.RETURNED).update(state=PurchasePlanLine.PENDING,
                                                              gm_comment="")
    plan.state, plan.submitted_at = PurchasePlan.SUBMITTED, timezone.now()
    plan.save(update_fields=["state", "submitted_at"])
    audit(user, "submit", f"Submitted purchase plan {plan}", plan.name, company=plan.company)
    notify_roles("gm", f"Purchase plan {plan} ({plan.period_label}) is waiting for your "
                       f"approval.", plan.get_absolute_url(), company=plan.company)
    return plan


@transaction.atomic
def decide_plan(user, plan, decisions, comment=""):
    """FR-49: approve, send back or reject line by line. ``decisions``: line
    id → (state, comment); lines not mentioned are approved."""
    if plan.state != PurchasePlan.SUBMITTED:
        raise ValidationError("Only submitted plans can be decided.")
    if not user.has_role("gm"):
        raise ValidationError("Only the General Manager decides purchase plans.")
    lines = list(plan.lines.all())
    for ln in lines:
        state, note = decisions.get(ln.pk, (PurchasePlanLine.APPROVED, ""))
        if state in (PurchasePlanLine.RETURNED, PurchasePlanLine.REJECTED) and not note:
            raise ValidationError(f"Add a comment for {ln.product.name}.")
        ln.state, ln.gm_comment = state, note
        ln.save(update_fields=["state", "gm_comment"])
    states = {ln.state for ln in lines}
    if PurchasePlanLine.RETURNED in states:
        plan.state = PurchasePlan.RETURNED
    elif states == {PurchasePlanLine.REJECTED}:
        plan.state = PurchasePlan.REJECTED
    else:
        plan.state, plan.approved_by, plan.approved_at = (PurchasePlan.APPROVED, user,
                                                          timezone.now())
    plan.decision_comment = comment
    plan.save()
    audit(user, "approve", f"Purchase plan {plan}: {plan.get_state_display()}", plan.name,
          new=comment, company=plan.company)
    notify(plan.prepared_by, f"Purchase plan {plan}: {plan.get_state_display().lower()}.",
           plan.get_absolute_url())
    return plan


@transaction.atomic
def create_rfqs(user, plan, warehouse=None):
    """One RFQ per vendor for the approved lines with a quantity."""
    from purchase.services import create_rfq

    if plan.state != PurchasePlan.APPROVED:
        raise ValidationError("Only approved plans can be turned into RFQs.")
    by_vendor = defaultdict(list)
    for ln in plan.lines.filter(state=PurchasePlanLine.APPROVED, final_qty__gt=0,
                                purchase_line__isnull=True).select_related("product", "vendor"):
        if ln.vendor is None:
            raise ValidationError(f"{ln.product.name} has no vendor price: add one first.")
        by_vendor[ln.vendor].append(ln)
    if not by_vendor:
        raise ValidationError("No approved quantities to order.")
    rfqs = []
    for vendor, lines in by_vendor.items():
        po = create_rfq(plan.company, vendor, [
            {"product": ln.product, "quantity": ln.final_qty, "plan_ref": plan.name}
            for ln in lines], user=user, warehouse=warehouse, origin=f"Plan {plan}")
        for ln, pl in zip(lines, po.lines.order_by("sequence", "id")):
            ln.purchase_line = pl
            ln.save(update_fields=["purchase_line"])
        rfqs.append(po)
    plan.state = PurchasePlan.ORDERED
    plan.save(update_fields=["state"])
    audit(user, "create", f"Created {len(rfqs)} RFQ(s) from plan {plan}", plan.name,
          company=plan.company)
    return rfqs

