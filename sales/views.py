import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.access import role_required
from core.exports import excel_response, pdf_response
from core.services import audit, exchange_rate
from core.tables import Col, Filter, table_view

from . import forms as F_
from . import roles as R
from . import services as S
from .models import CustomerTerms, Pricelist, SaleLine, SaleOrder

ZERO = Decimal(0)


def _err(request, e):
    for m in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, m)


def _co(request, model):
    return model.objects.for_company(request.company)


def visible_orders(request):
    """Sales representatives see the orders of their customers and
    territory; everyone else with access sees all."""
    qs = _co(request, SaleOrder)
    u = request.user
    if u.has_role(*R.OWN_ONLY) and not u.has_role(*[r for r in R.VIEW if r not in R.OWN_ONLY]):
        qs = qs.filter(Q(salesperson=u) | Q(created_by=u) | Q(customer__salesperson=u) |
                       Q(customer__region__in=u.regions.all())).distinct()
    return qs


ORDER_COLS = [
    Col("Number", "name", link=lambda o: o.get_absolute_url()),
    Col("Customer", "customer.name"), Col("Date", "date_order", fmt="date"),
    Col("Salesperson", "salesperson"), Col("Source", "origin"),
    Col("Currency", "currency.code"), Col("Total", "amount_total", fmt="money"),
    Col("Total (company)", "amount_total_company", fmt="money", total=True),
    Col("Status", "state", fmt="badge"),
]


def _order_list(request, title, qs, extra_cols=(), new=True):
    return table_view(request, title, qs.select_related("customer", "currency", "salesperson"),
                      ORDER_COLS + list(extra_cols), filters=[
        Filter("state", "Status", SaleOrder.STATES),
        Filter("salesperson", "Salesperson", [(u.pk, str(u)) for u in
                                              request.company.users.filter(is_active=True)]),
        Filter("from", "From", kind="date_from",
               apply=lambda qs, v: qs.filter(date_order__gte=v)),
        Filter("to", "To", kind="date_to", apply=lambda qs, v: qs.filter(date_order__lte=v)),
    ], search=["name", "customer__name", "client_order_ref", "origin"],
        new_url="/sales/orders/new/" if new and request.user.has_role(*R.EDIT) else None,
        new_label="New quotation")


@role_required(*R.VIEW)
def quotations(request):
    return _order_list(request, "Quotations", visible_orders(request).filter(
        state__in=[SaleOrder.DRAFT, SaleOrder.SENT, SaleOrder.TO_APPROVE]), [
        Col("Valid until", "validity_date", fmt="date")])


@role_required(*R.VIEW)
def orders(request):
    return _order_list(request, "Sales orders", visible_orders(request).filter(
        state__in=[SaleOrder.SALE, SaleOrder.DONE, SaleOrder.CANCELLED]), [
        Col("Delivery", lambda o: o.delivery_status(), fmt="badge"),
        Col("Invoicing", lambda o: o.invoice_status(), fmt="badge")])


@role_required(*R.APPROVE)
def to_approve(request):
    ids = [so.pk for so in _co(request, SaleOrder).filter(state=SaleOrder.TO_APPROVE)
           if S.can_approve(request.user, so)]
    return _order_list(request, "Sales orders to approve", _co(request, SaleOrder).filter(
        pk__in=ids), [Col("Reasons", lambda o: " ".join(a["text"] for a in o.approval_reasons))],
        new=False)


@role_required(*R.INVOICE)
def to_invoice(request):
    ids = [so.pk for so in _co(request, SaleOrder).filter(state=SaleOrder.SALE)
           .prefetch_related("lines__product") if so.invoice_status() == "to_invoice"]
    return _order_list(request, "Orders to invoice", _co(request, SaleOrder).filter(pk__in=ids),
                       [Col("Delivery", lambda o: o.delivery_status(), fmt="badge")], new=False)


def _rows(lines):
    rows = []
    for f in lines.forms:
        cd = getattr(f, "cleaned_data", {}) or {}
        if not cd.get("product") or cd.get("DELETE") or not cd.get("quantity"):
            continue
        rows.append({"product": cd["product"], "quantity": cd["quantity"],
                     "price_unit": cd.get("price_unit"), "discount": cd.get("discount") or 0,
                     "taxes": list(cd["taxes"]) if cd.get("taxes") else None,
                     "lot": cd.get("lot")})
    return rows


@role_required(*R.EDIT)
def order_edit(request, pk=None):
    so = get_object_or_404(visible_orders(request), pk=pk) if pk else None
    if so and so.state not in (SaleOrder.DRAFT, SaleOrder.SENT):
        messages.info(request, "Confirmed orders cannot be changed.")
        return redirect(so.get_absolute_url())
    data = request.POST if request.method == "POST" else None
    initial = {"date_order": timezone.localdate(), "salesperson": request.user}
    if request.GET.get("customer"):
        initial["customer"] = request.GET["customer"]
    form = F_.OrderForm(data, instance=so, company=request.company, initial=initial)
    lines = F_.LineFormSet(data, instance=so or SaleOrder(), prefix="ln",
                           form_kwargs={"company": request.company})
    if data and form.is_valid() and lines.is_valid():
        d = form.cleaned_data
        rows = _rows(lines)
        try:
            if not rows:
                raise ValidationError("Add at least one product.")
            if so is None:
                obj = S.create_order(
                    request.company, d["customer"], rows, user=request.user,
                    warehouse=d["warehouse"], origin=d["origin"], note=d["note"],
                    currency=d["currency"], pricelist=d["pricelist"],
                    payment_term=d["payment_term"], date_order=d["date_order"],
                    salesperson=d["salesperson"], client_order_ref=d["client_order_ref"],
                    commitment_date=d["commitment_date"])
                if d["validity_date"]:
                    obj.validity_date = d["validity_date"]
                    obj.save(update_fields=["validity_date"])
            else:
                obj = form.save(commit=False)
                obj.currency = d["currency"] or (obj.pricelist.currency if obj.pricelist
                                                 else so.currency)
                obj.save()
                obj.lines.all().delete()
                for n, r in enumerate(rows, start=1):
                    S.add_line(obj, sequence=n * 10, **r)
                S.compute_order(obj)
                audit(request.user, "update", f"Updated quotation {obj}", obj.name,
                      request=request)
            return redirect(obj.get_absolute_url())
        except (ValidationError, LookupError) as e:
            _err(request, e if isinstance(e, ValidationError) else ValidationError(str(e)))
    return render(request, "core/form.html", {
        "title": f"Edit {so}" if so else "New quotation", "form": form,
        "formsets": [{"title": "Products", "formset": lines}], "back": "/sales/quotations/",
        "intro": "Prices left empty come from the price list. Choose a lot only to sell a "
                 "specific lot (for example a near-expiry offer)."})


@role_required(*R.VIEW)
def order_detail(request, pk):
    from inventory.models import Picking

    so = get_object_or_404(visible_orders(request).select_related(
        "customer", "currency", "warehouse", "payment_term", "pricelist"), pk=pk)
    u = request.user
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "send" and u.has_role(*R.EDIT):
                S.mark_sent(u, so)
            elif action == "confirm" and u.has_role(*R.EDIT):
                S.confirm_order(u, so)
                messages.success(request, "Order confirmed." if so.state == SaleOrder.SALE
                                 else "Order sent for approval.")
            elif action == "approve" and u.has_role(*R.APPROVE):
                S.approve_order(u, so)
                messages.success(request, "Order approved and confirmed.")
            elif action == "reject" and u.has_role(*R.APPROVE):
                S.reject_order(u, so, request.POST.get("comment", "").strip())
            elif action == "cancel" and u.has_role(*R.EDIT):
                S.cancel_order(u, so)
            elif action == "invoice" and u.has_role(*R.INVOICE):
                inv = S.create_invoice(u, so)
                messages.success(request, "Draft invoice created. Check it and validate it.")
                return redirect(inv.get_absolute_url())
            return redirect(so.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    blockers, approvals, warnings = S.check_order(so) if so.is_quotation else ([], [], [])
    pickings = Picking.objects.filter(Q(moves__sale_line__order=so) |
                                      Q(moves__origin_move__sale_line__order=so)).distinct()
    invoices = sorted({il.invoice for ln in so.lines.all() for il in
                       ln.invoice_lines.select_related("invoice")}, key=lambda i: i.pk)
    terms = S.terms_for(request.company, so.customer)
    return render(request, "sales/order.html", {
        "so": so, "lines": so.lines.select_related("product", "lot").prefetch_related("taxes"),
        "blockers": blockers, "approvals": approvals, "warnings": warnings,
        "pickings": pickings, "invoices": invoices, "terms": terms,
        "exposure": S.credit_exposure(request.company, so.customer)
        if terms and terms.credit_limit is not None else None,
        "can_edit": u.has_role(*R.EDIT), "can_approve": S.can_approve(u, so)
        if so.state == SaleOrder.TO_APPROVE else False,
        "can_invoice": u.has_role(*R.INVOICE), "delivery_status": so.delivery_status(),
        "invoice_status": so.invoice_status()})


@role_required(*R.VIEW)
def order_pdf(request, pk):
    so = get_object_or_404(visible_orders(request).select_related("customer", "currency"),
                           pk=pk)
    rows = [[ln.product.sku, ln.description + (f" (lot {ln.lot.name})" if ln.lot_id else ""),
             ln.quantity, ln.product.uom.name, ln.price_unit,
             f"{ln.discount:g}%" if ln.discount else "", ln.subtotal]
            for ln in so.lines.select_related("product", "product__uom", "lot")]
    title = "Quotation" if so.is_quotation else "Sales order"
    paras = [f"{title} {so.name} – {so.date_order:%d %b %Y}", f"Customer: {so.customer}"]
    if so.client_order_ref:
        paras.append(f"Your reference: {so.client_order_ref}")
    if so.is_quotation and so.validity_date:
        paras.append(f"Valid until {so.validity_date:%d %b %Y}.")
    if so.payment_term:
        paras.append(f"Payment terms: {so.payment_term.note or so.payment_term}")
    paras.append(f"Total: {so.amount_untaxed:,.2f} + taxes {so.amount_tax:,.2f} = "
                 f"{so.amount_total:,.2f} {so.currency}")
    if so.note:
        paras.append(so.note)
    return pdf_response(f"{so.name.replace('/', '-')}.pdf", title, [{
        "title": "Products", "headers": ["Code", "Description", "Quantity", "Unit",
                                         f"Unit price ({so.currency})", "Discount", "Amount"],
        "rows": rows}], request, paragraphs=paras, inline=True)


# ---------------------------------------------------------------------------
# Price lists and customer terms
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def pricelists(request):
    return table_view(request, "Price lists", _co(request, Pricelist).select_related("currency"), [
        Col("Name", "name", link=lambda o: o.get_absolute_url()),
        Col("Currency", "currency.code"), Col("Rules", lambda o: o.items.count(), align="end"),
        Col("Customers", lambda o: CustomerTerms.objects.filter(pricelist=o).count(),
            align="end"), Col("Active", "is_active", fmt="bool"), Col("Notes", "notes"),
    ], search=["name"], new_url="/sales/pricelists/new/" if request.user.has_role(*R.PRICES)
        else None, new_label="New price list")


@role_required(*R.VIEW)
def pricelist_edit(request, pk=None):
    obj = get_object_or_404(_co(request, Pricelist), pk=pk) if pk else None
    if not request.user.has_role(*R.PRICES):
        if obj is None:
            return redirect("sales:pricelists")
        return render(request, "sales/pricelist.html", {"pl": obj, "items": obj.items.select_related(
            "product", "category")})
    data = request.POST if request.method == "POST" else None
    form = F_.PricelistForm(data, instance=obj, company=request.company,
                            initial={"currency": request.company.currency})
    items = F_.ItemFormSet(data, instance=obj or Pricelist(), prefix="it",
                           form_kwargs={"company": request.company})
    if data and form.is_valid() and items.is_valid():
        pl = form.save(commit=False)
        if obj is None:
            pl.company = request.company
        pl.save()
        items.instance = pl
        items.save()
        audit(request.user, "update" if obj else "create", f"Saved price list {pl}",
              f"PL-{pl.pk}", request=request)
        return redirect("sales:pricelists")
    return render(request, "core/form.html", {
        "title": f"Price list {obj}" if obj else "New price list", "form": form,
        "formsets": [{"title": "Rules", "formset": items}], "back": "/sales/pricelists/",
        "intro": "For each product the most specific rule applies: a product rule before a "
                 "category rule before an all-products rule, and the highest minimum "
                 "quantity reached. Products without a rule sell at their sales price."})


@role_required(*R.TERMS)
def terms(request):
    qs = _co(request, CustomerTerms).select_related("partner", "pricelist", "payment_term")
    return table_view(request, "Customer terms", qs, [
        Col("Customer", "partner.name", link=lambda o: f"/sales/terms/{o.pk}/"),
        Col("Price list", "pricelist"), Col("Payment terms", "payment_term"),
        Col("Credit limit", "credit_limit", fmt="money"),
        Col("Open (receivable + orders)", lambda o: S.credit_exposure(request.company, o.partner),
            fmt="money"), Col("Credit hold", "on_hold", fmt="bool"),
        Col("Min. shelf life (days)", "min_shelf_life_days", align="end"),
    ], filters=[Filter("on_hold", "Credit hold", [("1", "On hold")],
                       apply=lambda qs, v: qs.filter(on_hold=True))],
        search=["partner__name"], new_url="/sales/terms/new/", new_label="New customer terms")


@role_required(*R.TERMS)
def terms_edit(request, pk=None):
    obj = get_object_or_404(_co(request, CustomerTerms), pk=pk) if pk else None
    initial = {"partner": request.GET.get("customer")} if request.GET.get("customer") else {}
    form = F_.TermsForm(request.POST or None, instance=obj, company=request.company,
                        initial=initial)
    if request.method == "POST" and form.is_valid():
        t = form.save(commit=False)
        if obj is None:
            t.company = request.company
        old = f"limit={obj.credit_limit} hold={obj.on_hold}" if obj else ""
        t.save()
        audit(request.user, "update" if obj else "create", f"Saved terms of {t.partner}",
              f"TERMS-{t.pk}", old=old, new=f"limit={t.credit_limit} hold={t.on_hold}",
              request=request)
        return redirect("sales:terms")
    return render(request, "core/form.html", {"title": "Customer terms", "form": form,
                                              "back": "/sales/terms/"})


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
@role_required(*R.ANALYSIS)
def analysis(request):
    """Sales by customer, product, category, region, salesperson or month
    (confirmed orders, untaxed, company currency)."""
    today = timezone.localdate()
    start = request.GET.get("from") or (today - timedelta(days=365)).isoformat()
    end = request.GET.get("to") or today.isoformat()
    group = request.GET.get("by", "customer")
    lines = SaleLine.objects.filter(
        order__company=request.company, order__date_order__gte=start,
        order__date_order__lte=end, order__state__in=[SaleOrder.SALE, SaleOrder.DONE]
    ).select_related("order__customer__region", "order__currency", "order__salesperson",
                     "product", "product__category")
    data = defaultdict(lambda: {"qty": ZERO, "value": ZERO, "delivered": ZERO, "invoiced": ZERO,
                                "orders": set(), "list": ZERO})
    rates = {}
    for ln in lines:
        so = ln.order
        key = {"customer": so.customer.name, "product": ln.product.name,
               "category": str(ln.product.category),
               "region": so.customer.region.name if so.customer.region else "(no region)",
               "salesperson": str(so.salesperson or "(none)"),
               "month": so.date_order.strftime("%Y-%m")}.get(group, so.customer.name)
        rk = (so.currency_id, so.date_order)
        if rk not in rates:
            try:
                rates[rk] = exchange_rate(request.company, so.currency, so.date_order)
            except LookupError:
                rates[rk] = ZERO
        unit = ln.net_price * rates[rk]
        d = data[key]
        d["qty"] += ln.quantity
        d["value"] += ln.subtotal * rates[rk]
        d["list"] += ln.quantity * ln.list_price * rates[rk]
        d["delivered"] += ln.qty_delivered * unit
        d["invoiced"] += ln.qty_invoiced * unit
        d["orders"].add(so.pk)
    rows = sorted(data.items(), key=lambda kv: -kv[1]["value"])
    total = sum((v["value"] for _, v in rows), ZERO)
    q2 = Decimal("0.01")
    headers = [group.capitalize(), "Orders", "Quantity", "Sales (untaxed)", "Delivered value",
               "Invoiced value", "Avg. discount %", "Share %"]
    table = [[k, len(v["orders"]), v["qty"], v["value"].quantize(q2),
              v["delivered"].quantize(q2), v["invoiced"].quantize(q2),
              ((1 - v["value"] / v["list"]) * 100).quantize(Decimal("0.1")) if v["list"] else 0,
              (v["value"] * 100 / total).quantize(Decimal("0.1")) if total else 0]
             for k, v in rows]
    exp = request.GET.get("export")
    if exp in ("xlsx", "pdf"):
        fn = excel_response if exp == "xlsx" else pdf_response
        return fn(f"sales-analysis.{exp}", "Sales analysis",
                  [{"title": f"By {group}", "headers": headers, "rows": table}], request,
                  filters_text=f"{start} to {end}")
    return render(request, "sales/analysis.html", {
        "headers": headers, "rows": table, "total": total, "group": group, "start": start,
        "end": end, "chart": bool(table), "groups": ["customer", "product", "category",
                                                     "region", "salesperson", "month"],
        "chart_json": json.dumps([(r[0], float(r[3])) for r in (
            sorted(table) if group == "month" else table[:12])])})

