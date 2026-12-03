import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from contacts.models import Partner
from core.access import role_required
from core.exports import excel_response, pdf_response
from core.services import audit, exchange_rate
from core.tables import Col, Filter, table_view

from . import forms as F_
from . import roles as R
from . import services as S
from .models import PurchaseLine, PurchaseOrder, VendorPrice

ZERO = Decimal(0)


def _err(request, e):
    for m in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, m)


def _co(request, model):
    return model.objects.for_company(request.company)


ORDER_COLS = [
    Col("Number", "name", link=lambda o: o.get_absolute_url()),
    Col("Vendor", "vendor.name"), Col("Order date", "date_order", fmt="date"),
    Col("Expected", "date_planned", fmt="date"), Col("Source", "origin"),
    Col("Currency", "currency.code"), Col("Total", "amount_total", fmt="money"),
    Col("Total (company)", "amount_total_company", fmt="money", total=True),
    Col("Status", "state", fmt="badge"),
]


def _order_list(request, title, qs, extra_cols=(), new=True):
    return table_view(request, title, qs.select_related("vendor", "currency"),
                      ORDER_COLS + list(extra_cols), filters=[
        Filter("state", "Status", PurchaseOrder.STATES),
        Filter("vendor", "Vendor", [(p.pk, p.name) for p in _co(request, Partner).filter(
            is_vendor=True, parent=None)]),
        Filter("from", "From", kind="date_from",
               apply=lambda qs, v: qs.filter(date_order__gte=v)),
        Filter("to", "To", kind="date_to", apply=lambda qs, v: qs.filter(date_order__lte=v)),
    ], search=["name", "vendor__name", "vendor_ref", "origin"],
        new_url="/purchase/orders/new/" if new and request.user.has_role(*R.EDIT) else None,
        new_label="New RFQ")


@role_required(*R.VIEW)
def rfqs(request):
    return _order_list(request, "Requests for quotation", _co(request, PurchaseOrder).filter(
        state__in=[PurchaseOrder.RFQ, PurchaseOrder.SENT, PurchaseOrder.TO_APPROVE]))


@role_required(*R.VIEW)
def orders(request):
    return _order_list(request, "Purchase orders", _co(request, PurchaseOrder).filter(
        state__in=[PurchaseOrder.PURCHASE, PurchaseOrder.DONE, PurchaseOrder.CANCELLED]), [
        Col("Received", lambda o: o.receipt_status(), fmt="badge"),
        Col("Billed", lambda o: o.bill_status(), fmt="badge")])


@role_required(*R.APPROVE)
def to_approve(request):
    return _order_list(request, "Purchase orders to approve", _co(request, PurchaseOrder).filter(
        state=PurchaseOrder.TO_APPROVE), new=False)


@role_required(*R.BILL)
def to_bill(request):
    ids = [po.pk for po in _co(request, PurchaseOrder).filter(
        state=PurchaseOrder.PURCHASE).prefetch_related("lines__product")
        if po.bill_status() == "to_bill"]
    return _order_list(request, "Orders to bill", _co(request, PurchaseOrder).filter(pk__in=ids),
                       [Col("Received", lambda o: o.receipt_status(), fmt="badge")], new=False)


def _rows(lines):
    rows = []
    for f in lines.forms:
        cd = getattr(f, "cleaned_data", {}) or {}
        if not cd.get("product") or cd.get("DELETE") or not cd.get("quantity"):
            continue
        rows.append({"product": cd["product"], "quantity": cd["quantity"],
                     "price_unit": cd.get("price_unit"), "discount": cd.get("discount") or 0,
                     "taxes": list(cd["taxes"]) if cd.get("taxes") else None,
                     "date_planned": cd.get("date_planned")})
    return rows


@role_required(*R.EDIT)
def order_edit(request, pk=None):
    po = get_object_or_404(_co(request, PurchaseOrder), pk=pk) if pk else None
    if po and po.state not in (PurchaseOrder.RFQ, PurchaseOrder.SENT):
        messages.info(request, "Confirmed orders cannot be changed.")
        return redirect(po.get_absolute_url())
    data = request.POST if request.method == "POST" else None
    form = F_.OrderForm(data, instance=po, company=request.company,
                        initial={"date_order": timezone.localdate()})
    lines = F_.LineFormSet(data, instance=po or PurchaseOrder(), prefix="ln",
                           form_kwargs={"company": request.company})
    if data and form.is_valid() and lines.is_valid():
        d = form.cleaned_data
        rows = _rows(lines)
        try:
            if not rows:
                raise ValidationError("Add at least one product.")
            if po is None:
                extra = {k: d[k] for k in ("vendor_ref", "incoterm", "incoterm_place",
                                           "shipping_mode", "port_of_entry",
                                           "import_permit_no", "import_permit_expiry",
                                           "notes")}
                obj = S.create_rfq(request.company, d["vendor"], rows, user=request.user,
                                   warehouse=d["warehouse"], currency=d["currency"],
                                   origin=d["origin"], date_order=d["date_order"],
                                   payment_term=d["payment_term"], **extra)
                if d["country_of_origin"]:
                    obj.country_of_origin = d["country_of_origin"]
                    obj.save(update_fields=["country_of_origin"])
            else:
                obj = form.save(commit=False)
                obj.currency = d["currency"] or po.currency
                obj.save()
                obj.lines.all().delete()
                for n, r in enumerate(rows, start=1):
                    S.add_line(obj, sequence=n * 10, **r)
                S.compute_order(obj)
                audit(request.user, "update", f"Updated RFQ {obj}", obj.name, request=request)
            return redirect(obj.get_absolute_url())
        except (ValidationError, LookupError) as e:
            _err(request, e if isinstance(e, ValidationError) else ValidationError(str(e)))
    return render(request, "core/form.html", {
        "title": f"Edit {po}" if po else "New request for quotation", "form": form,
        "formsets": [{"title": "Products", "formset": lines}], "back": "/purchase/rfqs/",
        "intro": "Prices left empty come from the vendor's price list. Imports are entered "
                 "without VAT (it is paid at customs)."})


@role_required(*R.VIEW)
def order_detail(request, pk):
    from inventory.models import Picking

    po = get_object_or_404(_co(request, PurchaseOrder).select_related(
        "vendor", "currency", "warehouse", "payment_term"), pk=pk)
    u = request.user
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "send" and u.has_role(*R.EDIT):
                S.mark_sent(u, po)
            elif action == "confirm" and u.has_role(*R.EDIT):
                S.confirm_order(u, po)
                messages.success(request, "Order confirmed." if po.state == PurchaseOrder.PURCHASE
                                 else "Order sent for approval.")
            elif action == "approve" and u.has_role(*R.APPROVE):
                S.approve_order(u, po)
                messages.success(request, "Order approved and confirmed.")
            elif action == "reject" and u.has_role(*R.APPROVE):
                S.reject_order(u, po, request.POST.get("comment", "").strip())
            elif action == "cancel" and u.has_role(*R.EDIT):
                S.cancel_order(u, po)
            elif action == "bill" and u.has_role(*R.BILL):
                bill = S.create_bill(u, po, ref=request.POST.get("ref", "").strip())
                messages.success(request, f"Draft bill created. Check it and validate it.")
                return redirect(bill.get_absolute_url())
            return redirect(po.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    pickings = Picking.objects.filter(Q(moves__purchase_line__order=po) |
                                      Q(moves__origin_move__purchase_line__order=po)).distinct()
    bills = sorted({il.invoice for ln in po.lines.all() for il in ln.invoice_lines.select_related(
        "invoice")}, key=lambda i: i.pk)
    return render(request, "purchase/order.html", {
        "po": po, "lines": po.lines.select_related("product").prefetch_related("taxes"),
        "warnings": S.order_warnings(po) if po.is_rfq else [], "pickings": pickings,
        "bills": bills, "can_edit": u.has_role(*R.EDIT), "can_approve": u.has_role(*R.APPROVE),
        "can_bill": u.has_role(*R.BILL), "receipt_status": po.receipt_status(),
        "bill_status": po.bill_status()})


@role_required(*R.VIEW)
def order_pdf(request, pk):
    po = get_object_or_404(_co(request, PurchaseOrder).select_related("vendor", "currency"),
                           pk=pk)
    rows = [[ln.product.sku, ln.description, ln.quantity, ln.product.uom.name, ln.price_unit,
             f"{ln.discount:g}%" if ln.discount else "", ln.date_planned, ln.subtotal]
            for ln in po.lines.select_related("product", "product__uom")]
    title = "Request for quotation" if po.is_rfq else "Purchase order"
    paras = [f"{title} {po.name} – {po.date_order:%d %b %Y}", f"Vendor: {po.vendor}",
             f"Deliver to: {po.warehouse} {po.warehouse.address}"]
    if po.incoterm:
        paras.append(f"Incoterm: {po.get_incoterm_display()} {po.incoterm_place}")
    if po.shipping_mode:
        paras.append(f"Shipping: {po.get_shipping_mode_display()}"
                     + (f", port of entry {po.port_of_entry}" if po.port_of_entry else ""))
    if po.import_permit_no:
        paras.append(f"Import permit: {po.import_permit_no}"
                     + (f", valid to {po.import_permit_expiry:%d %b %Y}"
                        if po.import_permit_expiry else ""))
    if po.payment_term:
        paras.append(f"Payment terms: {po.payment_term.note or po.payment_term}")
    paras.append(f"Total: {po.amount_untaxed:,.2f} + taxes {po.amount_tax:,.2f} = "
                 f"{po.amount_total:,.2f} {po.currency}")
    if any(ln.product.is_cold_chain for ln in po.lines.all()):
        paras.append("Contains cold-chain products: ship with temperature loggers at the stated "
                     "storage condition; every lot needs its expiry date and certificate of "
                     "analysis.")
    if po.notes:
        paras.append(po.notes)
    return pdf_response(f"{po.name.replace('/', '-')}.pdf", title, [{
        "title": "Products", "headers": ["Code", "Description", "Quantity", "Unit",
                                         f"Unit price ({po.currency})", "Discount",
                                         "Expected", "Amount"], "rows": rows}], request,
        paragraphs=paras, inline=True)


# ---------------------------------------------------------------------------
# Vendor prices and vendors
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def prices(request):
    qs = _co(request, VendorPrice).select_related("vendor", "product", "currency")
    return table_view(request, "Vendor prices", qs, [
        Col("Product", "product.name", link=lambda o: f"/purchase/prices/{o.pk}/"
            if request.user.has_role(*R.PRICES) else None),
        Col("Vendor", "vendor.name"), Col("Vendor code", "vendor_code"),
        Col("Price", "price", fmt="money"), Col("Currency", "currency.code"),
        Col("MOQ", "min_qty", fmt="qty"), Col("Multiple", "order_multiple", fmt="qty"),
        Col("Lead time (days)", "lead_time_days", align="end"),
        Col("Valid to", "valid_to", fmt="date"), Col("Priority", "priority", align="end"),
        Col("Active", "is_active", fmt="bool"),
    ], filters=[Filter("vendor", "Vendor", [(p.pk, p.name) for p in _co(request, Partner).filter(
        is_vendor=True, parent=None)])], search=["product__name", "product__sku", "vendor__name",
                                                 "vendor_code"],
        new_url="/purchase/prices/new/" if request.user.has_role(*R.PRICES) else None,
        new_label="New vendor price")


@role_required(*R.PRICES)
def price_edit(request, pk=None):
    obj = get_object_or_404(_co(request, VendorPrice), pk=pk) if pk else None
    form = F_.VendorPriceForm(request.POST or None, instance=obj, company=request.company)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        if obj is None:
            item.company = request.company
        item.save()
        audit(request.user, "update" if obj else "create", f"Saved vendor price {item}",
              f"VP-{item.pk}", old=f"{obj.price}" if obj else "", new=f"{item.price}",
              request=request)
        return redirect("/purchase/prices/")
    return render(request, "core/form.html", {"title": "Vendor price", "form": form,
                                              "back": "/purchase/prices/"})


def vendor_performance(company, since):
    """Per vendor: orders, value, on-time receipts and average lead time."""
    from inventory.models import Picking

    out = defaultdict(lambda: {"orders": 0, "value": ZERO, "received": 0, "on_time": 0,
                               "lead_days": []})
    for po in PurchaseOrder.objects.for_company(company).filter(
            state__in=[PurchaseOrder.PURCHASE, PurchaseOrder.DONE], date_order__gte=since
    ).select_related("vendor"):
        v = out[po.vendor]
        v["orders"] += 1
        v["value"] += po.amount_total_company
        first = Picking.objects.filter(moves__purchase_line__order=po, kind=Picking.RECEIPT,
                                       state=Picking.DONE).order_by("done_at").first()
        if first:
            arrived = timezone.localdate(first.done_at)
            v["received"] += 1
            v["lead_days"].append((arrived - po.date_order).days)
            if po.date_planned is None or arrived <= po.date_planned:
                v["on_time"] += 1
    return out


@role_required(*R.VIEW)
def vendors(request):
    since = timezone.localdate() - timedelta(days=365)
    perf = vendor_performance(request.company, since)
    qs = _co(request, Partner).filter(is_vendor=True, parent=None).annotate(
        n_prices=Count("vendor_prices")).select_related("country").order_by("name")

    def p(o, key):
        return perf[o][key] if o in perf else 0

    return table_view(request, "Vendors", qs, [
        Col("Vendor", "name", link=lambda o: f"/contacts/{o.pk}/"),
        Col("Country", "country.name"), Col("Products priced", "n_prices", align="end"),
        Col("Orders (12 months)", lambda o: p(o, "orders"), align="end"),
        Col("Value (12 months)", lambda o: p(o, "value"), fmt="money", total=True),
        Col("On time %", lambda o: (Decimal(perf[o]["on_time"] * 100) / perf[o]["received"])
            if o in perf and perf[o]["received"] else None, fmt="pct"),
        Col("Average lead time (days)", lambda o: round(sum(perf[o]["lead_days"]) /
                                                        len(perf[o]["lead_days"]))
            if o in perf and perf[o]["lead_days"] else None, align="end"),
    ], search=["name"], intro="Performance over the last 12 months: on time means the first "
                              "receipt arrived by the expected date.")


@role_required(*R.ANALYSIS)
def analysis(request):
    """Purchases by vendor, product or month, in company currency."""
    today = timezone.localdate()
    start = request.GET.get("from") or (today - timedelta(days=365)).isoformat()
    end = request.GET.get("to") or today.isoformat()
    group = request.GET.get("by", "vendor")
    lines = PurchaseLine.objects.filter(
        order__company=request.company, order__date_order__gte=start,
        order__date_order__lte=end,
        order__state__in=[PurchaseOrder.PURCHASE, PurchaseOrder.DONE]).select_related(
        "order__vendor", "order__currency", "product", "product__category")
    data = defaultdict(lambda: {"qty": ZERO, "value": ZERO, "received": ZERO, "billed": ZERO,
                                "orders": set()})
    rates = {}
    for ln in lines:
        po = ln.order
        key = {"vendor": po.vendor.name, "product": ln.product.name,
               "category": str(ln.product.category),
               "month": po.date_order.strftime("%Y-%m")}.get(group, po.vendor.name)
        rk = (po.currency_id, po.date_order)
        if rk not in rates:
            try:
                rates[rk] = exchange_rate(request.company, po.currency, po.date_order)
            except LookupError:
                rates[rk] = Decimal(0)
        unit = ln.net_price * rates[rk]
        d = data[key]
        d["qty"] += ln.quantity
        d["value"] += ln.subtotal * rates[rk]
        d["received"] += ln.qty_received * unit
        d["billed"] += ln.qty_billed * unit
        d["orders"].add(po.pk)
    rows = sorted(data.items(), key=lambda kv: -kv[1]["value"])
    total = sum((v["value"] for _, v in rows), ZERO)
    headers = [group.capitalize(), "Orders", "Quantity", "Ordered value", "Received value",
               "Billed value", "Share %"]
    table = [[k, len(v["orders"]), v["qty"], v["value"].quantize(Decimal("0.01")),
              v["received"].quantize(Decimal("0.01")), v["billed"].quantize(Decimal("0.01")),
              (v["value"] * 100 / total).quantize(Decimal("0.1")) if total else 0]
             for k, v in rows]
    exp = request.GET.get("export")
    if exp in ("xlsx", "pdf"):
        fn = excel_response if exp == "xlsx" else pdf_response
        return fn(f"purchase-analysis.{exp}", "Purchase analysis",
                  [{"title": f"By {group}", "headers": headers, "rows": table}], request,
                  filters_text=f"{start} to {end}")
    return render(request, "purchase/analysis.html", {
        "headers": headers, "rows": table, "total": total, "group": group, "start": start,
        "end": end, "chart": bool(table),
        "chart_json": json.dumps([(r[0], float(r[3])) for r in table[:12]])})
