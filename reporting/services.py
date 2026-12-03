"""Management analytics computed from the ERP's own records (Theis analytics,
generalised): value at risk, stock ageing, sell-through, days of cover,
forecast accuracy, write-off value, recovered value, receivables and sales.

Every figure is in the company currency and for one company. Each dashboard
is a plain dict, so the same data drives the screen, the Excel and PDF
exports, the built-in story and the optional AI analysis:

    {"key", "title", "period": (start, end), "kpis": [Kpi], "charts": [chart],
     "tables": [{"title", "headers", "rows", "ai": bool}]}
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_noop as N_

from core.rules import rule_int

ZERO = Decimal(0)
PERIODS = [(30, N_("Last 30 days")), (90, N_("Last 90 days")), (180, N_("Last 6 months")),
           (365, N_("Last 12 months"))]

# Reference palette (dataviz skill): one emphasised hue, the rest recessive;
# status colours only for state.
BLUE, BLUE_SOFT, MUTED = "#2a78d6", "#86b6ef", "#c3c2b7"
GOOD, WARNING, SERIOUS, CRITICAL = "#0ca30c", "#fab219", "#ec835a", "#d03b3b"


@dataclass
class Kpi:
    key: str
    label: str
    value: Decimal
    fmt: str = "money"          # money | pct | days | qty
    hint: str = ""
    status: str = ""            # "" | good | warning | critical

    def display(self, currency=""):
        v = self.value
        if v is None:
            return "—"
        if self.fmt == "money":
            return f"{v:,.0f} {currency}".strip()
        if self.fmt == "pct":
            return f"{v:,.1f}%"
        if self.fmt == "days":
            return f"{v:,.0f} days"
        return f"{v:,.0f}"


def period(days, today=None):
    today = today or timezone.localdate()
    return today - timedelta(days=days - 1), today


def _q(v, places="0.01"):
    return (v or ZERO).quantize(Decimal(places))


def chart(cid, ctype, headline, subtitle, labels, series, unit):
    """``ctype``: bar | hbar | line. ``series``: [{"name", "data", "colors"?}]."""
    return {"id": cid, "type": ctype, "headline": headline, "subtitle": subtitle,
            "labels": [str(x) for x in labels], "unit": unit,
            "series": [{**s, "data": [float(v or 0) for v in s["data"]]} for s in series]}


def emphasis(n, index=0):
    return [BLUE if i == index else BLUE_SOFT for i in range(n)]


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------
class Costs:
    """Average unit cost per product, computed once per request."""

    def __init__(self, company):
        self.company, self._c = company, {}

    def __call__(self, product):
        from inventory.services import average_cost

        if product.pk not in self._c:
            self._c[product.pk] = average_cost(self.company, product) or ZERO
        return self._c[product.pk]


def stock_on_hand(company):
    """{product: quantity} of internal stock (quarantine included)."""
    from inventory.models import Location, Quant

    out = defaultdict(lambda: ZERO)
    for q in Quant.objects.filter(company=company, quantity__gt=0,
                                  location__usage=Location.INTERNAL).select_related("product"):
        out[q.product] += q.quantity
    return out


def stock_value_total(company):
    from inventory.services import stock_value
    return _q(stock_value(company))


def value_at_risk(company, costs=None, today=None):
    """Lots in stock that are expired or inside the near-expiry window: per
    lot quantity, value at cost and the part projected to stay unsold (sales
    continuing at the 12-month average, earliest expiry first)."""
    from inventory.services import lots_in_stock, projected_unsold

    costs = costs or Costs(company)
    today = today or timezone.localdate()
    limit = today + timedelta(days=rule_int("near_expiry_days", company))
    rows = []
    for lot in lots_in_stock(company).filter(expiry_date__isnull=False,
                                             expiry_date__lte=limit).select_related("product"):
        qty = lot.qty_on_hand
        cost = costs(lot.product)
        days = (lot.expiry_date - today).days
        unsold = qty if days < 0 else min(qty, projected_unsold(lot))
        rows.append({"lot": lot, "product": lot.product, "days": days, "qty": qty,
                     "value": _q(qty * cost), "unsold_qty": unsold,
                     "unsold_value": _q(unsold * cost), "expired": days < 0,
                     "hold": lot.get_hold_display()})
    rows.sort(key=lambda r: (r["days"], r["product"].name))
    return rows


def write_offs(company, start, end):
    """Write-offs approved (or disposed) whose request falls in the period."""
    from inventory.models import Scrap

    return list(Scrap.objects.for_company(company).filter(
        state__in=[Scrap.APPROVED, Scrap.DISPOSED], requested_at__date__gte=start,
        requested_at__date__lte=end).select_related("product", "lot", "reason").order_by(
        "-requested_at"))


def recovered(company, start, end, costs=None):
    """Near-expiry stock sold through offers to existing customers: accepted
    offers in the period, at cost (what would otherwise be written off)."""
    from inventory.models import NearExpiryOffer

    costs = costs or Costs(company)
    total, qty, n = ZERO, ZERO, 0
    for o in NearExpiryOffer.objects.for_company(company).filter(
            outcome=NearExpiryOffer.ACCEPTED, offered_at__date__gte=start,
            offered_at__date__lte=end).select_related("lot__product"):
        total += o.quantity * costs(o.lot.product)
        qty += o.quantity
        n += 1
    return _q(total), qty, n


def sold_qty(company, start, end):
    """{product_id: delivered less returned} in the period."""
    from inventory.models import Location, MoveLine

    out = defaultdict(lambda: ZERO)
    qs = MoveLine.objects.filter(company=company, done=True, date__date__gte=start,
                                 date__date__lte=end)
    for r in qs.filter(location_dest__usage=Location.CUSTOMER).values("product_id").annotate(
            t=Sum("quantity")):
        out[r["product_id"]] += r["t"] or ZERO
    for r in qs.filter(location_src__usage=Location.CUSTOMER).values("product_id").annotate(
            t=Sum("quantity")):
        out[r["product_id"]] -= r["t"] or ZERO
    return out


def stock_health(company, start, end, costs=None, on_hand=None):
    """Per product: on hand, value, sold in the period, sell-through % (sold
    / (sold + on hand)) and days of cover (on hand / average daily sales over
    the period)."""
    costs = costs or Costs(company)
    on_hand = on_hand if on_hand is not None else stock_on_hand(company)
    sold = sold_qty(company, start, end)
    days = (end - start).days + 1
    from products.models import Product

    products = {p.pk: p for p in Product.objects.for_company(company).filter(
        pk__in=set(sold) | {p.pk for p in on_hand})}
    rows = []
    for pk, product in products.items():
        qty = on_hand.get(product, ZERO)
        s = max(sold.get(pk, ZERO), ZERO)
        if not qty and not s:
            continue
        daily = s / days
        rows.append({"product": product, "on_hand": qty, "value": _q(qty * costs(product)),
                     "sold": s,
                     "sell_through": _q(s * 100 / (s + qty), "0.1") if (s + qty) else None,
                     "cover": int(qty / daily) if daily else None})
    rows.sort(key=lambda r: -r["value"])
    return rows


def ageing(company, costs=None):
    """Value by age band (days since the stock arrived)."""
    from inventory.models import Location, Quant
    from inventory.services import AGE_BANDS

    costs = costs or Costs(company)
    today = timezone.localdate()
    out = [ZERO] * len(AGE_BANDS)
    for q in Quant.objects.filter(company=company, quantity__gt=0,
                                  location__usage=Location.INTERNAL).select_related("product"):
        age = (today - timezone.localdate(q.in_date)).days
        idx = next(i for i, (lo, hi, _) in enumerate(AGE_BANDS) if hi is None or age <= hi)
        out[idx] += q.quantity * costs(q.product)
    return [(b[2], _q(v)) for b, v in zip(AGE_BANDS, out)]


def forecast_accuracy(company, months=6):
    """Overall accuracy (100 − weighted error) of the latest forecasts for
    complete months, and the per-product rows."""
    from planning.services import forecast_accuracy as rows_for

    rows = rows_for(company, months)
    f = sum((r[1] for r in rows), ZERO)
    a = sum((r[2] for r in rows), ZERO)
    err = sum((abs(r[1] - r[2]) for r in rows), ZERO)
    acc = max(ZERO, 100 - err * 100 / a) if a else None
    return (_q(acc, "0.1") if acc is not None else None), rows, f, a


def sales_and_margin(company, start, end):
    from accounting.reports import profit_and_loss

    pl = profit_and_loss(company, start, end)
    revenue = next(s["total"] for s in pl["sections"] if s["title"] == "Revenue")
    return revenue, pl["gross"], pl["gross_margin"]


def sales_by_month(company, months=12):
    """Revenue per calendar month from posted items (income accounts)."""
    from accounting.models import Account
    from accounting.reports import posted

    today = timezone.localdate()
    first = today.replace(day=1)
    keys = []
    d = first
    for _ in range(months):
        keys.append((d.year, d.month))
        d = (d - timedelta(days=1)).replace(day=1)
    keys.reverse()
    start = date(keys[0][0], keys[0][1], 1)
    out = {k: ZERO for k in keys}
    for it in posted(company).filter(account__account_type=Account.INCOME,
                                     date__gte=start).values("date", "debit", "credit"):
        k = (it["date"].year, it["date"].month)
        if k in out:
            out[k] += it["credit"] - it["debit"]
    return [(date(y, m, 1).strftime("%b %Y"), _q(v)) for (y, m), v in out.items()]


def receivables(company):
    from accounting.reports import aged_balances

    aged = aged_balances(company, "receivable")
    overdue = sum(aged["totals"][1:], ZERO)
    over90 = aged["totals"][-1]
    return aged, _q(aged["total"]), _q(overdue), _q(over90)


# ---------------------------------------------------------------------------
# Dashboards
# ---------------------------------------------------------------------------
def executive(company, days=90):
    """The executive briefing: the few numbers management acts on."""
    start, end = period(days)
    costs = Costs(company)
    cur = company.currency.code
    var = value_at_risk(company, costs)
    var_value = sum((r["value"] for r in var), ZERO)
    unsold_value = sum((r["unsold_value"] for r in var), ZERO)
    stock_total = stock_value_total(company)
    wo = write_offs(company, start, end)
    wo_value = sum((s.value for s in wo), ZERO)
    rec_value, _, rec_n = recovered(company, start, end, costs)
    rec_share = _q(rec_value * 100 / (rec_value + wo_value), "0.1") \
        if (rec_value + wo_value) else None
    acc, acc_rows, _, _ = forecast_accuracy(company, 6)
    revenue, gross, margin = sales_and_margin(company, start, end)
    _, _, overdue, over90 = receivables(company)
    health = stock_health(company, start, end, costs)
    sold_total = sum((r["sold"] for r in health), ZERO)
    on_hand_total = sum((r["on_hand"] for r in health), ZERO)
    sell_through = _q(sold_total * 100 / (sold_total + on_hand_total), "0.1") \
        if (sold_total + on_hand_total) else None
    valued = [(r["value"], r["cover"]) for r in health if r["cover"] is not None]
    cover = int(sum(v * c for v, c in valued) / sum(v for v, _ in valued)) \
        if valued and sum(v for v, _ in valued) else None
    risk_pct = _q(var_value * 100 / stock_total, "0.1") if stock_total else None
    low_acc = 100 - rule_int("mape_low_confidence_pct", company)

    kpis = [
        Kpi("sales", "Sales", revenue, hint=f"Invoiced, {days} days"),
        Kpi("margin", "Gross margin", margin, "pct"),
        Kpi("stock", "Stock value", stock_total, hint="At cost"),
        Kpi("risk", "Value at risk", var_value,
            hint=f"{risk_pct}% of stock" if risk_pct is not None else "Near expiry or expired",
            status="critical" if risk_pct and risk_pct >= 10 else
            "warning" if var_value else "good"),
        Kpi("unsold", N_("Projected unsold"), unsold_value,
            hint="Left at expiry at current sales",
            status="critical" if unsold_value else "good"),
        Kpi("writeoff", "Write-off value", wo_value, hint=f"{len(wo)} write-off(s)",
            status="warning" if wo_value else "good"),
        Kpi("recovered", "Recovered value", rec_value, hint=f"{rec_n} accepted offer(s)"),
        Kpi("recovered_share", "Recovered share", rec_share, "pct",
            hint="Recovered ÷ (recovered + written off)"),
        Kpi("sell_through", "Sell-through", sell_through, "pct",
            hint="Sold ÷ (sold + on hand)"),
        Kpi("cover", N_("Days of cover"), cover, "days", hint="Value-weighted"),
        Kpi("accuracy", "Forecast accuracy", acc, "pct", hint="Last 6 complete months",
            status="" if acc is None else "good" if acc >= low_acc else "warning"),
        Kpi("overdue", "Overdue receivables", overdue,
            hint=f"{over90:,.0f} {cur} over 90 days" if over90 else "",
            status="critical" if over90 else "warning" if overdue else "good"),
    ]
    # Charts
    by_product = defaultdict(lambda: ZERO)
    for r in var:
        by_product[r["product"].name] += r["unsold_value"] or r["value"]
    top = sorted(by_product.items(), key=lambda kv: -kv[1])[:8]
    monthly = sales_by_month(company, 12)
    ages = ageing(company, costs)
    wo_reason = defaultdict(lambda: ZERO)
    for s in wo:
        wo_reason[s.reason.label] += s.value
    charts = []
    if top:
        charts.append(chart(
            "risk_products", "hbar",
            f"{top[0][0]} carries the most value at risk", "Projected unsold value (or full "
            f"value for expired stock) by product, {cur}", [k for k, _ in top],
            [{"name": "Value at risk", "data": [v for _, v in top],
              "colors": emphasis(len(top))}], cur))
    if any(v for _, v in monthly):
        best = max(range(len(monthly)), key=lambda i: monthly[i][1])
        charts.append(chart(
            "sales_trend", "bar", f"Sales peaked in {monthly[best][0]}",
            f"Invoiced sales per month, {cur}", [k for k, _ in monthly],
            [{"name": "Sales", "data": [v for _, v in monthly],
              "colors": emphasis(len(monthly), best)}], cur))
    if any(v for _, v in ages):
        old = ages[-1][1] + ages[-2][1]
        charts.append(chart(
            "ageing", "bar", f"{_pct(old, sum(v for _, v in ages))}% of stock value is over "
                             f"180 days old", f"Stock value by age band, {cur}",
            [k for k, _ in ages], [{"name": "Stock value", "data": [v for _, v in ages],
                                    "colors": [BLUE_SOFT, BLUE_SOFT, WARNING, CRITICAL]}], cur))
    if wo_reason:
        items = sorted(wo_reason.items(), key=lambda kv: -kv[1])
        charts.append(chart(
            "writeoff_reasons", "hbar", f"{items[0][0]} is the main write-off reason",
            f"Write-off value by reason, {cur}", [k for k, _ in items],
            [{"name": "Write-off value", "data": [v for _, v in items],
              "colors": emphasis(len(items))}], cur))
    tables = [
        {"title": N_("Value at risk by lot"), "ai": True,
         "headers": [N_("Product"), N_("Lot"), N_("Expiry"), N_("Days left"), N_("On hand"), f"Value ({cur})",
                     N_("Projected unsold"), f"Unsold value ({cur})", N_("Status")],
         "rows": [[r["product"].name, r["lot"].name, r["lot"].expiry_date, r["days"], r["qty"],
                   r["value"], r["unsold_qty"], r["unsold_value"], r["hold"]]
                  for r in var]},
        {"title": N_("Slowest-moving stock"), "ai": True,
         "headers": [N_("Product"), N_("On hand"), f"Value ({cur})", N_("Sold"), N_("Sell-through %"),
                     N_("Days of cover")],
         "rows": [[r["product"].name, r["on_hand"], r["value"], r["sold"], r["sell_through"],
                   r["cover"]] for r in sorted(
             health, key=lambda r: -(r["cover"] if r["cover"] is not None else 10 ** 6))[:10]
             if r["on_hand"]]},
        {"title": N_("Forecast accuracy by product"), "ai": True,
         "headers": [N_("Product"), N_("Forecast"), N_("Actual"), N_("Error %")],
         "rows": [[p.name, f, a, e] for p, f, a, e in acc_rows]},
    ]
    return {"key": "executive", "title": N_("Executive briefing"), "period": (start, end),
            "days": days, "currency": cur, "kpis": kpis, "charts": charts, "tables": tables,
            "facts": {"var": var, "health": health, "write_offs": wo,
                      "risk_pct": risk_pct, "low_accuracy": low_acc}}


def stock(company, days=90):
    """Stock health: value at risk, sell-through, days of cover and ageing."""
    start, end = period(days)
    costs = Costs(company)
    cur = company.currency.code
    var = value_at_risk(company, costs)
    health = stock_health(company, start, end, costs)
    ages = ageing(company, costs)
    total = sum((r["value"] for r in health), ZERO)
    var_value = sum((r["value"] for r in var), ZERO)
    unsold = sum((r["unsold_value"] for r in var), ZERO)
    no_sales = [r for r in health if r["on_hand"] and not r["sold"]]
    long_cover = [r for r in health if r["cover"] is not None and r["cover"] > 365]
    kpis = [
        Kpi("stock", "Stock value", total, hint="At cost"),
        Kpi("risk", "Value at risk", var_value, status="warning" if var_value else "good"),
        Kpi("unsold", N_("Projected unsold"), unsold, status="critical" if unsold else "good"),
        Kpi("no_sales", "Products with no sales", Decimal(len(no_sales)), "qty",
            hint=f"in {days} days"),
        Kpi("long_cover", "Over a year of cover", Decimal(len(long_cover)), "qty",
            hint="products"),
    ]
    top = health[:10]
    charts = []
    if top:
        charts.append(chart(
            "cover", "hbar", "Days of cover for the products holding the most value",
            f"On hand ÷ average daily sales over {days} days",
            [r["product"].name for r in top],
            [{"name": N_("Days of cover"), "data": [min(r["cover"] or 0, 999) for r in top],
              "colors": [CRITICAL if r["cover"] is None or r["cover"] > 365 else
                         WARNING if r["cover"] > 180 else BLUE for r in top]}], "days"))
    if any(v for _, v in ages):
        charts.append(chart("ageing", "bar", "Stock value by age", f"Days since arrival, {cur}",
                            [k for k, _ in ages],
                            [{"name": "Stock value", "data": [v for _, v in ages],
                              "colors": [BLUE_SOFT, BLUE_SOFT, WARNING, CRITICAL]}], cur))
    tables = [
        {"title": N_("Stock health by product"), "ai": True,
         "headers": [N_("SKU"), N_("Product"), N_("On hand"), f"Value ({cur})", f"Sold ({days} days)",
                     N_("Sell-through %"), N_("Days of cover")],
         "rows": [[r["product"].sku, r["product"].name, r["on_hand"], r["value"], r["sold"],
                   r["sell_through"], r["cover"]] for r in health]},
        {"title": N_("Value at risk by lot"), "ai": True,
         "headers": [N_("Product"), N_("Lot"), N_("Expiry"), N_("Days left"), N_("On hand"), f"Value ({cur})",
                     N_("Projected unsold"), f"Unsold value ({cur})", N_("Status")],
         "rows": [[r["product"].name, r["lot"].name, r["lot"].expiry_date, r["days"], r["qty"],
                   r["value"], r["unsold_qty"], r["unsold_value"], r["hold"]] for r in var]},
        {"title": N_("Stock ageing"), "ai": True, "headers": [N_("Age"), f"Value ({cur})"],
         "rows": [[k, v] for k, v in ages]},
    ]
    return {"key": "stock", "title": N_("Stock health"), "period": (start, end), "days": days,
            "currency": cur, "kpis": kpis, "charts": charts, "tables": tables,
            "facts": {"var": var, "health": health}}


def writeoff_dashboard(company, days=365):
    start, end = period(days)
    cur = company.currency.code
    wo = write_offs(company, start, end)
    total = sum((s.value for s in wo), ZERO)
    rec_value, _, rec_n = recovered(company, start, end)
    share = _q(rec_value * 100 / (rec_value + total), "0.1") if (rec_value + total) else None
    disposal = sum((s.disposal_cost or ZERO for s in wo), ZERO)
    pending = [s for s in wo if s.state == s.APPROVED]
    kpis = [
        Kpi("writeoff", "Write-off value", total, hint=f"{len(wo)} write-off(s)"),
        Kpi("disposal", "Disposal cost", disposal),
        Kpi("recovered", "Recovered value", rec_value, hint=f"{rec_n} accepted offer(s)"),
        Kpi("recovered_share", "Recovered share", share, "pct"),
        Kpi("awaiting", "Awaiting disposal", Decimal(len(pending)), "qty",
            status="warning" if pending else ""),
    ]
    by_month = defaultdict(lambda: ZERO)
    by_reason = defaultdict(lambda: ZERO)
    for s in wo:
        by_month[timezone.localdate(s.requested_at).strftime("%Y-%m")] += s.value
        by_reason[s.reason.label] += s.value
    charts = []
    if by_month:
        keys = sorted(by_month)
        labels = [datetime.strptime(k, "%Y-%m").strftime("%b %Y") for k in keys]
        charts.append(chart("writeoff_months", "bar", "Write-off value by month",
                            f"Approved write-offs at cost, {cur}", labels,
                            [{"name": "Write-off value", "data": [by_month[k] for k in keys],
                              "colors": emphasis(len(keys), len(keys) - 1)}], cur))
    if by_reason:
        items = sorted(by_reason.items(), key=lambda kv: -kv[1])
        charts.append(chart("writeoff_reasons", "hbar", f"{items[0][0]} is the main reason",
                            f"Write-off value by reason, {cur}", [k for k, _ in items],
                            [{"name": "Write-off value", "data": [v for _, v in items],
                              "colors": emphasis(len(items))}], cur))
    tables = [{"title": N_("Write-offs"), "ai": True,
               "headers": [N_("Reference"), N_("Requested"), N_("Product"), N_("Lot"), N_("Quantity"), N_("Reason"),
                           f"Value ({cur})", N_("Status"), N_("Disposal certificate")],
               "rows": [[s.name, timezone.localdate(s.requested_at), s.product.name,
                         s.lot.name if s.lot else "", s.quantity, s.reason.label, s.value,
                         s.get_state_display(), s.certificate_ref] for s in wo]}]
    return {"key": "writeoffs", "title": N_("Write-offs and recovery"), "period": (start, end),
            "days": days, "currency": cur, "kpis": kpis, "charts": charts, "tables": tables,
            "facts": {"write_offs": wo}}


DASHBOARDS = {"executive": executive, "stock": stock, "writeoffs": writeoff_dashboard}


def _pct(part, whole):
    return round(float(part) * 100 / float(whole)) if whole else 0
