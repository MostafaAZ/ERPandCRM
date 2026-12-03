import json
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render

from core.access import role_required
from core.exports import excel_response
from core.models import Region
from core.rules import rule_int
from core.tables import Col, Filter, table_view
from inventory.models import Warehouse
from products.models import Product

from . import forms as F_
from . import roles as R
from . import services as S
from .models import Forecast, HistoryImport, PurchasePlan, PurchasePlanLine, SalesHistory


def _err(request, e):
    for m in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, m)


def _co(request, model):
    return model.objects.for_company(request.company)


# ---------------------------------------------------------------------------
# Sales history and import
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def history(request):
    regions = Region.objects.filter(country=request.company.country)
    return table_view(request, "Sales history", _co(request, SalesHistory).select_related(
        "product", "region", "source"), [
        Col("Month", lambda h: f"{h.period:%b %Y}"), Col("Product", "product.name"),
        Col("Region", "region.name"), Col("Customer", "customer_name"),
        Col("Order", "order_ref"), Col("Quantity", "quantity", fmt="qty", total=True),
        Col("Amount", "amount", fmt="money", total=True),
        Col("Import", lambda h: h.source_id and f"#{h.source_id}",
            link=lambda h: h.source and h.source.get_absolute_url()),
    ], filters=[
        Filter("region", "Region", [(r.pk, r.name) for r in regions]),
        Filter("product", "Product", [(p.pk, p.name) for p in _co(request, Product).filter(
            product_type="goods")]),
        Filter("from", "From", kind="date_from", apply=lambda qs, v: qs.filter(period__gte=v)),
        Filter("to", "To", kind="date_to", apply=lambda qs, v: qs.filter(period__lte=v)),
    ], search=["product__name", "product__sku", "customer_name", "order_ref"],
        new_url="/planning/history/import/" if request.user.has_role(*R.EDIT) else None,
        new_label="Import history",
        intro="Monthly sales from before go-live. Forecasts add the ERP's own deliveries to "
              "these figures.")


@role_required(*R.EDIT)
def import_new(request):
    form = F_.ImportForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            imp = S.stage_import(request.company, request.user, form.cleaned_data["file"])
            return redirect(imp.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    recent = _co(request, HistoryImport)[:10]
    return render(request, "planning/import_new.html", {"form": form, "recent": recent})


@role_required(*R.EDIT)
def import_template(request):
    rows = [["2026-01", "Cairo", "Example Vet Clinic", "SO-1001", "SKU-001", 120, 45.5, ""]]
    return excel_response("sales-history-template.xlsx", "Sales history template", [{
        "title": "History", "headers": ["Date", "Region", "Customer", "Order number",
                                        "Product", "Quantity", "Unit price", "Total"],
        "rows": rows}], request)


@role_required(*R.EDIT)
def import_detail(request, pk):
    imp = get_object_or_404(_co(request, HistoryImport), pk=pk)
    unknown = S.unknown_regions(imp) if imp.state == HistoryImport.PREVIEW else []
    regions = list(Region.objects.filter(country=request.company.country, is_active=True))
    if request.method == "POST" and imp.state == HistoryImport.PREVIEW:
        if request.POST.get("action") == "cancel":
            imp.state, imp.staged_rows = HistoryImport.CANCELLED, []
            imp.save(update_fields=["state", "staged_rows"])
            messages.info(request, "Import cancelled. Nothing was saved.")
            return redirect("planning:history")
        by_id = {str(r.pk): r for r in regions}
        mapping = {raw: by_id.get(request.POST.get(f"region_{i}", ""))
                   for i, raw in enumerate(unknown)}
        try:
            S.confirm_import(request.user, imp, mapping)
            messages.success(request, f"Imported {imp.rows_accepted} rows.")
            return redirect("planning:history")
        except ValidationError as e:
            _err(request, e)
    preview = imp.staged_rows[:20]
    names = dict(_co(request, Product).filter(pk__in={r["product"] for r in preview})
                 .values_list("pk", "name"))
    region_names = {r.pk: r.name for r in regions}
    for r in preview:
        r["product_name"] = names.get(r["product"], "")
        r["region_name"] = region_names.get(r.get("region"), r["raw_region"])
    return render(request, "planning/import.html", {
        "imp": imp, "unknown": list(enumerate(unknown)), "regions": regions,
        "preview": preview})


# ---------------------------------------------------------------------------
# Forecasts
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def forecasts(request):
    qs = _co(request, Forecast).select_related("created_by", "category").annotate(
        n=Count("products")).order_by("-created_at")
    return table_view(request, "Demand forecasts", qs, [
        Col("Forecast", "name", link=lambda f: f.get_absolute_url()),
        Col("Created", "created_at", fmt="date"), Col("By", "created_by"),
        Col("From", lambda f: f"{f.start_period:%b %Y}"), Col("Months", "horizon_months"),
        Col("Category", "category"), Col("Lines", "n", fmt="qty"),
    ], search=["name"], new_url="/planning/forecasts/new/" if request.user.has_role(*R.EDIT)
        else None, new_label="New forecast")


@role_required(*R.EDIT)
def forecast_new(request):
    form = F_.ForecastForm(request.POST or None, initial={
        "horizon": rule_int("forecast_horizon_months", request.company)})
    if request.method == "POST" and form.is_valid():
        try:
            fc = S.generate_forecast(request.company, request.user,
                                     form.cleaned_data["horizon"],
                                     form.cleaned_data["category"])
            return redirect(fc.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "form": form, "title": "New demand forecast", "back": "/planning/forecasts/",
        "intro": "Each product and region is forecast from its monthly sales: seasonal "
                 "smoothing with two years of history, a six-month moving average with at "
                 "least six months, and a manual estimate otherwise."})


@role_required(*R.VIEW)
def forecast_detail(request, pk):
    fc = get_object_or_404(_co(request, Forecast), pk=pk)
    fps = list(fc.products.select_related("product", "region").prefetch_related("lines"))
    periods = [ln.period for ln in fps[0].lines.all()] if fps else []
    if request.GET.get("export") == "xlsx":
        rows = [[fp.product.sku, fp.product.name, fp.region.name if fp.region else "",
                 fp.get_method_display(), float(fp.mape) if fp.mape is not None else None]
                + [float(ln.quantity) for ln in fp.lines.all()] + [float(fp.total)]
                for fp in fps]
        return excel_response(f"{fc.name.replace('/', '-')}.xlsx", f"Forecast {fc}", [{
            "title": "Forecast", "headers": ["SKU", "Product", "Region", "Method", "MAPE %"]
            + [f"{p:%b %Y}" for p in periods] + ["Total"], "rows": rows}], request)
    form = F_.PlanForm(request.POST or None)
    if request.method == "POST" and request.user.has_role(*R.EDIT) and form.is_valid():
        try:
            plan = S.build_plan(request.user, fc, form.cleaned_data["period_label"])
            return redirect(plan.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "planning/forecast.html", {
        "fc": fc, "fps": fps, "periods": periods, "form": form,
        "can_edit": request.user.has_role(*R.EDIT), "plans": fc.plans.all(),
        "flags": sum(1 for fp in fps if fp.low_confidence or fp.insufficient_history)})


@role_required(*R.VIEW)
def forecast_product(request, pk, fp):
    fc = get_object_or_404(_co(request, Forecast), pk=pk)
    fp = get_object_or_404(fc.products.select_related("product", "region"), pk=fp)
    if request.method == "POST" and request.user.has_role(*R.EDIT):
        try:
            qty = Decimal(request.POST.get("quantity") or "x")
            S.set_manual_estimate(request.user, fp, qty, request.POST.get("reason", "").strip())
            messages.success(request, "Manual estimate saved.")
            return redirect(request.path)
        except (ValidationError, InvalidOperation) as e:
            _err(request, e if isinstance(e, ValidationError) else
                 ValidationError("Enter a monthly quantity."))
    end = S.add_months(fc.start_period, -1)
    actual = S.actuals(request.company, fp.product, fp.region_id, end, 24)
    lines = list(fp.lines.all())
    labels = [f"{p:%b %Y}" for p, _ in actual] + [f"{ln.period:%b %Y}" for ln in lines]
    chart = {"labels": labels,
             "actual": [float(q) for _, q in actual] + [None] * len(lines),
             "forecast": [None] * (len(actual) - 1) + [float(actual[-1][1])]
             + [float(ln.quantity) for ln in lines]}
    return render(request, "planning/forecast_product.html", {
        "fc": fc, "fp": fp, "lines": lines, "chart": json.dumps(chart),
        "can_edit": request.user.has_role(*R.EDIT)})


@role_required(*R.VIEW)
def accuracy(request):
    months = int(request.GET.get("months") or 6) if (request.GET.get("months") or "6").isdigit() \
        else 6
    months = months if months in (3, 6, 12) else 6
    rows = S.forecast_accuracy(request.company, months)
    table = [[p.sku, p.name, float(f), float(a), float(e) if e is not None else None]
             for p, f, a, e in rows]
    if request.GET.get("export") == "xlsx":
        return excel_response("forecast-accuracy.xlsx", "Forecast accuracy", [{
            "title": "Accuracy", "headers": ["SKU", "Product", "Forecast", "Actual", "Error %"],
            "rows": table}], request)
    tf = sum(r[2] for r in table)
    ta = sum(r[3] for r in table)
    overall = round(abs(tf - ta) * 100 / ta, 1) if ta else None
    return render(request, "planning/accuracy.html", {"rows": rows, "overall": overall,
                                                      "tf": tf, "ta": ta, "months": months,
                                                      "month_options": (3, 6, 12)})


# ---------------------------------------------------------------------------
# Purchase plans
# ---------------------------------------------------------------------------
@role_required(*(R.VIEW + R.DECIDE))
def plans(request):
    qs = _co(request, PurchasePlan).select_related("forecast", "prepared_by").prefetch_related(
        "lines")
    return table_view(request, "Purchase plans", qs, [
        Col("Plan", "name", link=lambda p: p.get_absolute_url()), Col("Period", "period_label"),
        Col("Forecast", "forecast.name", link=lambda p: p.forecast.get_absolute_url()),
        Col("Prepared by", "prepared_by"), Col("Created", "created_at", fmt="date"),
        Col("Value", "total_value", fmt="money", total=True),
        Col("MOQ surplus", "total_surplus_value", fmt="money"),
        Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", PurchasePlan.STATES)], search=["name", "period_label"],
        intro="Build a plan from a forecast's page.")


def _plan_export(request, plan, lines):
    headers = ["SKU", "Product", "Vendor", "Lead time (days)", "Demand", "Safety stock",
               "Usable stock", "Excluded (near expiry)", "On order", "Recommended", "MOQ",
               "Rounded", "Surplus", "Surplus value", "Final", "Reason", "Left at expiry",
               "Unit cost", "Value", "Status", "GM comment"]
    rows = [[ln.product.sku, ln.product.name, str(ln.vendor or ""), ln.lead_time_days,
             ln.forecast_qty, ln.safety_stock, ln.usable_stock, ln.excluded_stock,
             ln.open_po_qty, ln.recommended_qty, ln.moq, ln.rounded_qty, ln.moq_surplus_qty,
             ln.moq_surplus_value, ln.final_qty, ln.override_reason,
             ln.projected_left_at_expiry, ln.unit_cost, ln.line_value,
             ln.get_state_display(), ln.gm_comment] for ln in lines]
    return excel_response(f"{plan.name.replace('/', '-')}.xlsx", f"Purchase plan {plan}",
                          [{"title": "Plan", "headers": headers, "rows": rows}], request)


@role_required(*(R.VIEW + R.DECIDE))
def plan_detail(request, pk):
    plan = get_object_or_404(_co(request, PurchasePlan), pk=pk)
    lines = list(plan.lines.select_related("product", "vendor", "purchase_line__order"))
    if request.GET.get("export") == "xlsx":
        return _plan_export(request, plan, lines)
    u = request.user
    can_edit, can_decide = u.has_role(*R.EDIT), u.has_role(*R.DECIDE)
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action.startswith("override-") and can_edit:
                ln = get_object_or_404(plan.lines, pk=int(action.split("-")[1]))
                try:
                    qty = Decimal(request.POST.get(f"qty_{ln.pk}") or "x")
                except InvalidOperation:
                    raise ValidationError("Enter a quantity.")
                S.override_line(u, ln, qty, request.POST.get(f"reason_{ln.pk}", "").strip())
                messages.success(request, f"{ln.product.name} updated.")
            elif action == "submit" and can_edit:
                S.submit_plan(u, plan)
                messages.success(request, "Plan sent to the General Manager.")
            elif action == "decide" and can_decide:
                decisions = {ln.pk: (request.POST.get(f"state_{ln.pk}", PurchasePlanLine.APPROVED),
                                     request.POST.get(f"comment_{ln.pk}", "").strip())
                             for ln in lines}
                S.decide_plan(u, plan, decisions, request.POST.get("comment", "").strip())
                messages.success(request, f"Plan {plan.get_state_display().lower()}.")
            elif action == "rfqs" and can_edit:
                wh = _co(request, Warehouse).filter(pk=request.POST.get("warehouse") or 0).first()
                rfqs = S.create_rfqs(u, plan, wh)
                messages.success(request, "Created " + ", ".join(str(p) for p in rfqs) + ".")
            return redirect(plan.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    editable = can_edit and plan.state in (PurchasePlan.DRAFT, PurchasePlan.RETURNED)
    return render(request, "planning/plan.html", {
        "plan": plan, "lines": lines, "can_edit": can_edit, "can_decide": can_decide,
        "editable": editable, "line_states": PurchasePlanLine.STATES,
        "warehouses": _co(request, Warehouse).filter(is_active=True),
        "at_risk": [ln for ln in lines if ln.at_risk],
        "rfqs": sorted({ln.purchase_line.order for ln in lines if ln.purchase_line},
                       key=lambda o: o.pk)})

