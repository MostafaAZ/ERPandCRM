from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, F, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import role_required
from core.exports import pdf_response
from core.models import ReasonCode
from core.rules import rule_int
from core.services import audit
from core.tables import Col, Filter, table_view
from products.models import Product, ProductCategory

from . import forms as F_
from . import roles as R
from . import services as S
from .models import (StockMove, ExpiryAlert, LandedCost, Location, Lot, MoveLine, NearExpiryOffer, Picking,
                     QualityCheck, Quant, Recall, Scrap, StockCount, StockCountLine,
                     ValuationLayer, Warehouse)


def _err(request, e):
    for m in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, m)


def _co(request, model):
    return model.objects.for_company(request.company)


def _warehouse_choices(request):
    return [(w.pk, w.name) for w in _co(request, Warehouse)]


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def overview(request):
    c = request.company
    today = timezone.localdate()
    pick = _co(request, Picking)
    window = today + timedelta(days=rule_int("near_expiry_days", c))
    cards = [
        ("Receipts to process", pick.filter(kind__in=[Picking.RECEIPT, Picking.RETURN_IN],
                                            state__in=[Picking.READY, Picking.WAITING]).count(),
         "/inventory/receipts/", "bi-box-arrow-in-down"),
        ("Deliveries ready", pick.filter(kind=Picking.DELIVERY, state=Picking.READY).count(),
         "/inventory/deliveries/", "bi-truck"),
        ("Waiting for stock", pick.filter(state=Picking.WAITING).exclude(
            kind__in=[Picking.RECEIPT, Picking.RETURN_IN]).count(), "/inventory/deliveries/",
         "bi-hourglass-split"),
        ("Lots in quarantine", _co(request, QualityCheck).filter(
            state=QualityCheck.PENDING).count(), "/inventory/quality/", "bi-shield-exclamation"),
        ("Near-expiry lots", S.lots_in_stock(c).filter(expiry_date__gte=today,
                                                       expiry_date__lte=window).count(),
         "/inventory/expiry/", "bi-hourglass-bottom"),
        ("Expired lots in stock", S.lots_in_stock(c).filter(expiry_date__lt=today).count(),
         "/inventory/expiry/?show=expired", "bi-exclamation-octagon"),
        ("Write-offs to approve", _co(request, Scrap).filter(state=Scrap.PENDING).count(),
         "/inventory/scraps/?state=pending", "bi-trash"),
        ("Open recalls", _co(request, Recall).filter(state=Recall.OPEN).count(),
         "/inventory/recalls/", "bi-megaphone"),
    ]
    late = pick.filter(scheduled_date__lt=today).exclude(
        state__in=[Picking.DONE, Picking.CANCELLED]).select_related("partner")[:10]
    return render(request, "inventory/overview.html", {
        "cards": cards, "late": late, "value": S.stock_value(c),
        "warehouses": _co(request, Warehouse).filter(is_active=True)})


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------
KIND_TITLES = {"receipts": ([Picking.RECEIPT], "Receipts"),
               "deliveries": ([Picking.DELIVERY], "Deliveries"),
               "internal": ([Picking.INTERNAL], "Internal transfers"),
               "returns": ([Picking.RETURN_IN, Picking.RETURN_OUT], "Returns")}


def _picking_list(request, which):
    kinds, title = KIND_TITLES[which]
    qs = _co(request, Picking).filter(kind__in=kinds).select_related("partner", "warehouse")
    new = None
    if request.user.has_role(*R.OPERATE) and which in ("receipts", "internal"):
        new = f"/inventory/transfers/new/{kinds[0]}/"
    return table_view(request, title, qs, [
        Col("Reference", "name", link=lambda o: o.get_absolute_url()),
        Col("Kind", "get_kind_display") if which == "returns" else Col("Warehouse", "warehouse"),
        Col("Partner", "partner"),
        Col("Scheduled", "scheduled_date", fmt="date"),
        Col("Source document", "origin"),
        Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", Picking.STATES),
                Filter("warehouse", "Warehouse", _warehouse_choices(request)),
                Filter("late", "Late only", kind="check", apply=lambda qs, v: qs.filter(
                    scheduled_date__lt=timezone.localdate()).exclude(
                    state__in=[Picking.DONE, Picking.CANCELLED]))],
        search=["name", "origin", "partner__name"], new_url=new,
        new_label="New " + title.lower().rstrip("s"),
        row_class=lambda o: "table-warning" if o.scheduled_date < timezone.localdate()
        and o.state not in (Picking.DONE, Picking.CANCELLED) else "")


@role_required(*R.VIEW)
def receipts(request):
    return _picking_list(request, "receipts")


@role_required(*R.VIEW)
def deliveries(request):
    return _picking_list(request, "deliveries")


@role_required(*R.VIEW)
def internal(request):
    return _picking_list(request, "internal")


@role_required(*R.VIEW)
def returns(request):
    return _picking_list(request, "returns")


@role_required(*R.OPERATE)
def picking_new(request, kind):
    if kind not in (Picking.RECEIPT, Picking.INTERNAL, Picking.DELIVERY, Picking.RETURN_OUT):
        raise Http404
    data = request.POST if request.method == "POST" else None
    form = F_.PickingForm(data, company=request.company, kind=kind)
    lines = F_.MoveFormSet(data, prefix="m", form_kwargs={"company": request.company})
    if data and form.is_valid() and lines.is_valid():
        rows = [f.cleaned_data for f in lines if f.cleaned_data.get("product")
                and f.cleaned_data.get("quantity")]
        try:
            p = S.create_picking(request.company, kind, form.cleaned_data["warehouse"],
                                 [{"product": r["product"], "quantity": r["quantity"]}
                                  for r in rows],
                                 user=request.user, partner=form.cleaned_data.get("partner"),
                                 origin=form.cleaned_data["origin"],
                                 scheduled_date=form.cleaned_data["scheduled_date"],
                                 location_src=form.cleaned_data.get("location_src"),
                                 location_dest=form.cleaned_data.get("location_dest"),
                                 note=form.cleaned_data["note"])
            messages.success(request, f"Transfer {p} created.")
            return redirect(p.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": f"New {dict(Picking.KINDS)[kind].lower()}", "form": form,
        "formsets": [{"title": "Products", "formset": lines}],
        "back": "/inventory/receipts/" if kind == Picking.RECEIPT else "/inventory/internal/"})


@role_required(*R.VIEW)
def picking_detail(request, pk):
    p = get_object_or_404(_co(request, Picking).select_related(
        "partner", "warehouse", "location_src", "location_dest"), pk=pk)
    moves = list(p.moves.select_related("product", "location_src", "location_dest"))
    for m in moves:
        m.line_list = list(m.lines.select_related("lot", "location_src", "location_dest"))
    can = request.user.has_role(*R.OPERATE)
    return render(request, "inventory/picking.html", {
        "p": p, "moves": moves, "can_operate": can and p.state not in (Picking.DONE,
                                                                       Picking.CANCELLED),
        "checks": p.quality_checks.select_related("lot"),
        "can_return": can and p.state == Picking.DONE and p.kind in (Picking.DELIVERY,
                                                                     Picking.RECEIPT)})


@role_required(*R.OPERATE)
@require_POST
def picking_action(request, pk):
    p = get_object_or_404(_co(request, Picking), pk=pk)
    action = request.POST.get("action")
    try:
        if action == "check":
            S.check_availability(p)
            messages.info(request, "Availability checked (FEFO).")
        elif action == "unreserve":
            for m in p.moves.all():
                S.unreserve_move(m)
            S._update_picking_state(p)
        elif action == "cold_chain":
            p.cold_chain_checked = True
            p.save(update_fields=["cold_chain_checked"])
            audit(request.user, "update", f"Cold-chain packaging checked on {p}", p.name,
                  request=request)
        elif action == "validate":
            S.validate_picking(request.user, p,
                               create_backorder=request.POST.get("backorder", "1") == "1")
            messages.success(request, f"{p} validated.")
        elif action == "cancel":
            S.cancel_picking(request.user, p)
            messages.info(request, f"{p} cancelled.")
    except ValidationError as e:
        _err(request, e)
    return redirect(p.get_absolute_url())


@role_required(*R.OPERATE)
def receipt_lots(request, pk):
    """Enter the lots received on an incoming transfer."""
    p = get_object_or_404(_co(request, Picking), pk=pk, kind__in=[Picking.RECEIPT,
                                                                  Picking.RETURN_IN])
    if p.state in (Picking.DONE, Picking.CANCELLED):
        return redirect(p.get_absolute_url())
    moves = list(p.moves.exclude(state=StockMove.DONE).select_related("product"))
    initial = []
    for m in moves:
        existing = list(m.lines.filter(done=False))
        if existing:
            initial += [{"move": m.pk, "lot_name": ln.lot_name or (ln.lot.name if ln.lot else ""),
                         "expiry_date": ln.expiry_date or (ln.lot.expiry_date if ln.lot else None),
                         "manufacture_date": ln.manufacture_date, "quantity": ln.quantity}
                        for ln in existing]
        else:
            initial.append({"move": m.pk, "quantity": m.quantity})
    extra = 2
    fs = F_.ReceiptLotFormSet(request.POST or None, initial=initial, prefix="l",
                              form_kwargs={"moves": moves})
    fs.extra = extra
    if request.method == "POST" and fs.is_valid():
        by_move = defaultdict(list)
        for f in fs:
            d = f.cleaned_data
            if d and d.get("quantity"):
                by_move[d["move"]].append(d)
        try:
            for m in moves:
                S.set_receipt_lots(m, by_move.get(m.pk, []), request.user)
            messages.success(request, "Lots saved. Validate the receipt when the goods are in.")
            return redirect(p.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "inventory/receipt_lots.html", {"p": p, "formset": fs})


@role_required(*R.VIEW)
def picking_pdf(request, pk):
    """Delivery note or receipt slip with lot numbers and expiry dates."""
    p = get_object_or_404(_co(request, Picking).select_related("partner"), pk=pk)
    rows = []
    for ln in MoveLine.objects.filter(move__picking=p).select_related("product", "lot"):
        lot = ln.lot
        rows.append([ln.product.sku, ln.product.name, lot.name if lot else ln.lot_name,
                     lot.expiry_date if lot else ln.expiry_date, ln.quantity, ln.product.uom.name,
                     ln.product.get_storage_display()])
    title = {Picking.DELIVERY: "Delivery note", Picking.RECEIPT: "Goods received note",
             Picking.RETURN_IN: "Return receipt"}.get(p.kind, "Transfer slip")
    paras = [f"Reference: {p.name}", f"Date: {timezone.localtime(p.done_at):%d %b %Y}"
             if p.done_at else f"Scheduled: {p.scheduled_date:%d %b %Y}"]
    if p.partner:
        addr = p.partner.address_of("delivery")
        paras.append(f"{'Customer' if p.kind == Picking.DELIVERY else 'Partner'}: {p.partner}, "
                     f"{addr.street} {addr.city}".strip(", "))
    if p.origin:
        paras.append(f"Source document: {p.origin}")
    if any(m.product.is_cold_chain for m in p.moves.all()):
        paras.append("Contains cold-chain products: keep at the stated storage condition. "
                     f"Cold-chain packaging checked: {'yes' if p.cold_chain_checked else 'no'}.")
    return pdf_response(f"{p.name.replace('/', '-')}.pdf", title, [{
        "title": title, "headers": ["Code", "Product", "Lot", "Expiry", "Quantity", "Unit",
                                    "Storage"], "rows": rows}], request, paragraphs=paras,
        landscape=False, inline=True)


@role_required(*R.OPERATE)
def picking_return(request, pk):
    """Return a delivery (from the customer) or a receipt (to the vendor)."""
    p = get_object_or_404(_co(request, Picking), pk=pk, state=Picking.DONE,
                          kind__in=[Picking.DELIVERY, Picking.RECEIPT])
    lines = list(MoveLine.objects.filter(move__picking=p, done=True).select_related(
        "product", "lot", "move"))
    if request.method == "POST":
        rows = []
        for ln in lines:
            try:
                qty = Decimal(request.POST.get(f"qty-{ln.pk}") or 0)
            except Exception:
                qty = Decimal(0)
            if qty > ln.quantity:
                messages.error(request, f"Cannot return more {ln.product.name} than moved.")
                return redirect(request.path)
            if qty > 0:
                rows.append((ln, qty))
        if not rows:
            messages.error(request, "Enter a quantity to return.")
        else:
            try:
                ret = S.create_return(request.user, p, rows)
                messages.success(request, f"Return {ret} created.")
                return redirect(ret.get_absolute_url())
            except ValidationError as e:
                _err(request, e)
    return render(request, "inventory/return.html", {"p": p, "lines": lines})


# ---------------------------------------------------------------------------
# Quality
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def quality(request):
    qs = _co(request, QualityCheck).select_related("product", "lot", "picking", "location")
    if "state" not in request.GET:
        qs = qs.filter(state=QualityCheck.PENDING)
    return table_view(request, "Quality checks", qs, [
        Col("Check", lambda o: f"QC-{o.pk:05d}", link=lambda o: o.get_absolute_url()),
        Col("Kind", "get_kind_display"),
        Col("Product", "product.name"), Col("Lot", "lot.name"),
        Col("Expiry", "lot.expiry_date", fmt="date"),
        Col("Quantity", "quantity", fmt="qty"),
        Col("Transfer", "picking.name"),
        Col("Low shelf life", "low_shelf_life", fmt="bool"),
        Col("Arrived", "created_at", fmt="date"),
        Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", QualityCheck.STATES),
                Filter("kind", "Kind", QualityCheck.KINDS)],
        search=["lot__name", "product__name", "picking__name"],
        intro="Received and returned lots wait in quarantine until QA releases them. "
              "Quarantine stock is never reserved or sold.")


@role_required(*R.VIEW)
def qc_detail(request, pk):
    qc = get_object_or_404(_co(request, QualityCheck).select_related(
        "product", "lot", "picking", "location"), pk=pk)
    form = None
    if request.user.has_role(*R.QA) and qc.state == QualityCheck.PENDING:
        form = F_.InspectForm(request.POST or None, instance=qc)
        if request.method == "POST" and form.is_valid():
            d = form.cleaned_data
            try:
                S.inspect(request.user, qc, approved=d["approved_qty"],
                          rejected=d["rejected_qty"], reason=d["reason"],
                          disposition=d["disposition"], storage_ok=d["storage_ok"],
                          documents_ok=d["documents_ok"], notes=d["notes"])
                messages.success(request, "Inspection recorded.")
                return redirect(qc.get_absolute_url())
            except ValidationError as e:
                _err(request, e)
    days_left = qc.lot.days_to_expiry
    return render(request, "inventory/qc.html", {
        "qc": qc, "form": form, "days_left": days_left,
        "min_days": S.min_receipt_days(qc.product, request.company),
        "shelf_pct": qc.lot.shelf_life_pct()})


# ---------------------------------------------------------------------------
# Stock, lots, moves
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def stock(request):
    qs = Quant.objects.filter(company=request.company, location__usage=Location.INTERNAL,
                              quantity__gt=0).select_related("product", "lot", "location",
                                                             "product__category", "product__uom")
    return table_view(request, "Stock on hand", qs, [
        Col("Product", "product.name", link=lambda o: f"/inventory/products/{o.product_id}/"),
        Col("Lot", "lot.name", link=lambda o: o.lot.get_absolute_url() if o.lot else None),
        Col("Expiry", "lot.expiry_date", fmt="date"),
        Col("Location", "location"),
        Col("On hand", "quantity", fmt="qty", total=True),
        Col("Reserved", "reserved", fmt="qty", total=True),
        Col("Unit", "product.uom"),
        Col("Quarantine", "location.is_quarantine", fmt="bool"),
        Col("Hold", lambda o: o.lot.get_hold_display() if o.lot and o.lot.hold != Lot.OK
            else ""),
    ], filters=[
        Filter("warehouse", "Warehouse", _warehouse_choices(request),
               apply=lambda qs, v: qs.filter(location__warehouse_id=v)),
        Filter("category", "Category", [(c.pk, str(c)) for c in ProductCategory.objects.all()],
               apply=lambda qs, v: qs.filter(Q(product__category_id=v) |
                                             Q(product__category__parent_id=v))),
        Filter("cold", "Cold chain only", kind="check", apply=lambda qs, v: qs.filter(
            product__storage__in=["refrigerated", "frozen"])),
        Filter("quarantine", "Quarantine only", kind="check",
               apply=lambda qs, v: qs.filter(location__is_quarantine=True)),
        Filter("expiry_to", "Expiring by", kind="date_to",
               apply=lambda qs, v: qs.filter(lot__expiry_date__lte=v)),
    ], search=["product__name", "product__sku", "lot__name"])


@role_required(*R.VIEW)
def product_stock(request, pk):
    product = get_object_or_404(_co(request, Product), pk=pk)
    lots = Lot.objects.filter(product=product, stock__quantity__gt=0,
                              stock__location__usage=Location.INTERNAL).distinct()
    c = request.company
    return render(request, "inventory/product.html", {
        "product": product, "lots": lots,
        "on_hand": S.stock_on_hand(c, product), "sellable": S.available_to_sell(c, product),
        "min_days": S.min_sale_days(product, c),
        "avg_sales": S.avg_monthly_sales(c, product),
        "avg_cost": S.average_cost(c, product), "value": S.stock_value(c, product),
        "moves": MoveLine.objects.filter(product=product, done=True).select_related(
            "lot", "location_src", "location_dest", "move")[:30]})


@role_required(*R.VIEW)
def lots(request):
    qs = _co(request, Lot).select_related("product").annotate(
        on_hand=Sum("stock__quantity", filter=Q(stock__location__usage=Location.INTERNAL)))
    if request.GET.get("all") != "1":
        qs = qs.filter(on_hand__gt=0)
    return table_view(request, "Lots", qs, [
        Col("Lot", "name", link=lambda o: o.get_absolute_url()),
        Col("Product", "product.name"),
        Col("Manufactured", "manufacture_date", fmt="date"),
        Col("Expiry", "expiry_date", fmt="date"),
        Col("Days left", "days_to_expiry", align="end"),
        Col("On hand", "on_hand", fmt="qty", total=True),
        Col("Hold", "hold", fmt="badge", badge_value=lambda o: {
            "ok": "done", "blocked": "blocked", "recalled": "recalled"}[o.hold]),
    ], filters=[Filter("hold", "Hold", Lot.HOLDS),
                Filter("all", "Include empty lots", kind="check", apply=lambda qs, v: qs)],
        search=["name", "product__name", "product__sku", "vendor_lot"])


@role_required(*R.VIEW)
def lot_detail(request, pk):
    lot = get_object_or_404(_co(request, Lot).select_related("product", "vendor"), pk=pk)
    c = request.company
    t = S.trace(lot)
    u = request.user
    near = lot.near_expiry_since is not None or (
        lot.days_to_expiry is not None and lot.days_to_expiry <= rule_int("near_expiry_days", c))
    return render(request, "inventory/lot.html", {
        "lot": lot, "trace": t, "alerts": lot.alerts.all()[:20],
        "offers": lot.offers.select_related("customer", "offered_by"),
        "scraps": lot.scraps.all(), "recalls": lot.recalls.all(), "near": near,
        "avg_sales": S.avg_monthly_sales(c, lot.product),
        "unsold": S.projected_unsold(lot) if near else None,
        "can_offer": u.has_role(*R.OFFER) and near and lot.hold == Lot.OK
        and not lot.is_expired,
        "can_scrap": u.has_role(*R.SCRAP_REQUEST),
        "can_hold": u.has_role("qa", "inventory")})


@role_required("qa", "inventory")
@require_POST
def lot_hold(request, pk):
    lot = get_object_or_404(_co(request, Lot), pk=pk)
    if lot.hold == Lot.RECALLED:
        messages.error(request, "A recalled lot is released by closing the recall.")
    elif lot.hold == Lot.OK:
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Give a reason for blocking the lot.")
            return redirect(lot.get_absolute_url())
        lot.hold, lot.hold_reason = Lot.BLOCKED, reason
        lot.save(update_fields=["hold", "hold_reason"])
        audit(request.user, "update", f"Blocked lot {lot}", f"LOT-{lot.pk}", new=reason,
              request=request)
    else:
        lot.hold, lot.hold_reason = Lot.OK, ""
        lot.save(update_fields=["hold", "hold_reason"])
        audit(request.user, "update", f"Unblocked lot {lot}", f"LOT-{lot.pk}", request=request)
    return redirect(lot.get_absolute_url())


@role_required(*R.OFFER)
def lot_offer(request, pk):
    lot = get_object_or_404(_co(request, Lot), pk=pk)
    form = F_.OfferForm(request.POST or None, company=request.company)
    if request.method == "GET":
        form.initial["quantity"] = lot.qty_sellable
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            S.record_offer(request.user, lot, d["customer"], d["quantity"], d["outcome"],
                           d["note"], d["unit_price"])
            messages.success(request, "Offer recorded.")
            return redirect(lot.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": f"Offer lot {lot} ({lot.product.name}) to a customer", "form": form,
        "intro": "Existing customers who may take near-expiry stock before it must be written "
                 "off. The customer's licence, registration and cold-chain checks apply.",
        "back": lot.get_absolute_url()})


@role_required(*R.OFFER)
@require_POST
def offer_outcome(request, pk):
    offer = get_object_or_404(_co(request, NearExpiryOffer), pk=pk)
    outcome = request.POST.get("outcome")
    if outcome in dict(NearExpiryOffer.OUTCOMES):
        offer.outcome = outcome
        offer.save(update_fields=["outcome"])
        S.mark_actioned(offer.lot)
        audit(request.user, "update", f"Offer outcome {outcome} for lot {offer.lot}",
              f"LOT-{offer.lot_id}", request=request)
    return redirect(offer.lot.get_absolute_url())


@role_required(*R.VIEW)
def moves(request):
    qs = MoveLine.objects.filter(company=request.company, done=True).select_related(
        "product", "lot", "location_src", "location_dest", "move", "user")
    return table_view(request, "Moves history", qs, [
        Col("Date", "date", fmt="datetime"),
        Col("Reference", "move.reference"),
        Col("Product", "product.name"),
        Col("Lot", "lot.name", link=lambda o: o.lot.get_absolute_url() if o.lot else None),
        Col("From", "location_src"), Col("To", "location_dest"),
        Col("Quantity", "quantity", fmt="qty"),
        Col("By", "user"),
    ], filters=[
        Filter("date_from", "From", kind="date_from",
               apply=lambda qs, v: qs.filter(date__date__gte=v)),
        Filter("date_to", "To", kind="date_to", apply=lambda qs, v: qs.filter(date__date__lte=v)),
        Filter("type", "Type", [("in", "Receipts"), ("out", "Deliveries"),
                                ("internal", "Internal"), ("adjust", "Adjustments"),
                                ("scrap", "Scrap")], apply=_move_type),
    ], search=["product__name", "lot__name", "move__reference"], per_page=100)


def _move_type(qs, v):
    return {
        "in": qs.filter(location_src__usage=Location.VENDOR),
        "out": qs.filter(location_dest__usage=Location.CUSTOMER),
        "internal": qs.filter(location_src__usage=Location.INTERNAL,
                              location_dest__usage=Location.INTERNAL),
        "adjust": qs.filter(Q(location_src__usage=Location.LOSS) |
                            Q(location_dest__usage=Location.LOSS)),
        "scrap": qs.filter(location_dest__usage=Location.SCRAP),
    }.get(v, qs)


# ---------------------------------------------------------------------------
# Expiry
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def expiry(request):
    c = request.company
    today = timezone.localdate()
    window = rule_int("near_expiry_days", c)
    show = request.GET.get("show", "near")
    qs = S.lots_in_stock(c).filter(expiry_date__isnull=False).select_related("product")
    if show == "expired":
        qs = qs.filter(expiry_date__lt=today)
    elif show == "all":
        pass
    else:
        qs = qs.filter(expiry_date__gte=today, expiry_date__lte=today + timedelta(days=window))
    qs = qs.order_by("expiry_date")
    if request.method == "POST" and request.user.has_role("inventory", "admin"):
        out = S.run_expiry_scan(c)
        messages.success(request, f"Expiry scan: {out['scanned']} lots checked, "
                                  f"{out['near_expiry']} newly near expiry, {out['expired']} "
                                  f"expired, {out['escalated']} escalated.")
        return redirect(request.path)
    costs = {}

    def value(o):
        if o.product_id not in costs:
            costs[o.product_id] = S.average_cost(c, o.product)
        return S.money(o.qty_on_hand * costs[o.product_id])

    return table_view(request, "Expiry monitoring", qs, [
        Col("Lot", "name", link=lambda o: o.get_absolute_url()),
        Col("Product", "product.name"),
        Col("Expiry", "expiry_date", fmt="date"),
        Col("Days left", "days_to_expiry", align="end"),
        Col("On hand", "qty_on_hand", fmt="qty"),
        Col("Value at cost", value, fmt="money", total=True),
        Col("Near expiry since", "near_expiry_since", fmt="date"),
        Col("Last action", "last_action_at", fmt="date"),
        Col("Escalated", "escalated", fmt="bool"),
    ], filters=[Filter("show", "Show", [("near", f"Near expiry (≤ {window} days)"),
                                        ("expired", "Expired"), ("all", "All with expiry")],
                       apply=lambda qs, v: qs)],
        search=["name", "product__name"], template="inventory/expiry.html",
        extra={"alerts": _co(request, ExpiryAlert).filter(state=ExpiryAlert.OPEN)
               .select_related("lot__product")[:30],
               "can_scan": request.user.has_role("inventory", "admin"), "window": window},
        row_class=lambda o: "table-danger" if o.is_expired else
        ("table-warning" if o.days_to_expiry <= S.min_sale_days(o.product, c) else ""))


# ---------------------------------------------------------------------------
# Counts
# ---------------------------------------------------------------------------
@role_required(*R.COUNT)
def counts(request):
    qs = _co(request, StockCount).select_related("warehouse", "assigned_to")
    if not request.user.has_role("inventory", "admin", "gm"):
        qs = qs.filter(assigned_to=request.user)
    return table_view(request, "Stock counts", qs, [
        Col("Count", "name", link=lambda o: o.get_absolute_url()),
        Col("Type", "get_count_type_display"), Col("Warehouse", "warehouse"),
        Col("Scope", "get_scope_display"), Col("Date", "scheduled_date", fmt="date"),
        Col("Counter", "assigned_to"), Col("Accuracy", "accuracy", fmt="pct"),
        Col("Adjusted value", "adjustment_value", fmt="money"),
        Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", StockCount.STATES)],
        new_url="/inventory/counts/new/" if request.user.has_role(*R.COUNT_MANAGE) else None,
        new_label="Schedule a count")


@role_required(*R.COUNT_MANAGE)
def count_new(request):
    form = F_.CountForm(request.POST or None, company=request.company)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            count = S.schedule_count(
                request.user, request.company, warehouse=d["warehouse"],
                assigned_to=d["assigned_to"], count_type=d["count_type"], scope=d["scope"],
                scheduled_date=d["scheduled_date"], location=d["location"],
                category=d["category"], lot_ids=[lt.pk for lt in d["lots"]])
            messages.success(request, f"Count {count} scheduled.")
            return redirect(count.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": "Schedule a stock count", "form": form, "back": "/inventory/counts/",
        "intro": "Counted stock is frozen from the start of the count until it is submitted. "
                 "The counter sees a blind sheet without system quantities."})


@role_required(*R.COUNT)
def count_detail(request, pk):
    count = get_object_or_404(_co(request, StockCount).select_related("warehouse"), pk=pk)
    u = request.user
    is_counter = count.assigned_to_id == u.pk
    manager = u.has_role("inventory", "admin")
    if count.state == StockCount.SCHEDULED and manager and request.method == "POST" \
            and request.POST.get("action") == "start":
        try:
            S.start_count(count)
        except ValidationError as e:
            _err(request, e)
        return redirect(count.get_absolute_url())
    if request.method == "POST" and request.POST.get("action") == "cancel" and manager:
        try:
            S.cancel_count(u, count)
        except ValidationError as e:
            _err(request, e)
        return redirect(count.get_absolute_url())
    if count.state == StockCount.IN_PROGRESS and (is_counter or u.is_superuser):
        return _count_sheet(request, count)
    if count.state == StockCount.SUBMITTED and manager:
        return _reconcile(request, count)
    # Counters never see system quantities, even after submitting.
    blind = not (manager or u.has_role("gm"))
    return render(request, "inventory/count.html", {
        "count": count, "blind": blind, "manager": manager,
        "lines": count.lines.select_related("product", "lot", "location", "reason")})


def _count_sheet(request, count):
    lines = list(count.lines.filter(state__in=[StockCountLine.PENDING, StockCountLine.RECOUNT])
                 .select_related("product", "lot", "location"))
    extras = F_.ExtraCountFormSet(request.POST or None, prefix="x",
                                  form_kwargs={"company": request.company,
                                               "warehouse": count.warehouse})
    if request.method == "POST" and extras.is_valid():
        entries = {}
        for ln in lines:
            raw = request.POST.get(f"c-{ln.pk}", "").strip()
            try:
                counted = Decimal(raw) if raw else None
            except Exception:
                counted = None
            entries[ln.pk] = {"counted": counted, "not_found": bool(request.POST.get(f"nf-{ln.pk}"))}
        ex = [f.cleaned_data for f in extras if f.cleaned_data.get("product")
              and f.cleaned_data.get("quantity") and f.cleaned_data.get("location")]
        try:
            S.submit_count(request.user, count, entries, ex)
            messages.success(request, "Count submitted. Thank you.")
            return redirect("/inventory/counts/")
        except ValidationError as e:
            _err(request, e)
    return render(request, "inventory/count_sheet.html", {"count": count, "lines": lines,
                                                          "extras": extras})


def _reconcile(request, count):
    lines = list(count.lines.filter(state=StockCountLine.FLAGGED).select_related(
        "product", "lot", "location"))
    reasons = ReasonCode.objects.filter(kind="count-variance", is_active=True)
    if request.method == "POST":
        decisions = {}
        for ln in lines:
            action = request.POST.get(f"a-{ln.pk}")
            if action == "recount":
                decisions[ln.pk] = {"action": "recount"}
            elif action == "post":
                decisions[ln.pk] = {"action": "post", "reason": reasons.filter(
                    pk=request.POST.get(f"r-{ln.pk}") or 0).first()}
        try:
            S.reconcile_count(request.user, count, decisions)
            messages.success(request, "Reconciliation saved.")
            return redirect(count.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "inventory/count_reconcile.html", {
        "count": count, "lines": lines, "reasons": reasons,
        "threshold": rule_int("count_approval_value", request.company),
        "others": count.lines.exclude(state=StockCountLine.FLAGGED).select_related(
            "product", "lot", "location")})


# ---------------------------------------------------------------------------
# Approvals (count adjustments and write-offs)
# ---------------------------------------------------------------------------
@role_required(*R.APPROVE)
def approvals(request):
    u = request.user
    if request.method == "POST":
        kind, pk = request.POST.get("kind"), request.POST.get("pk")
        approve = request.POST.get("decision") == "approve"
        comment = request.POST.get("comment", "").strip()
        try:
            if kind == "count" and u.has_role("gm"):
                line = get_object_or_404(StockCountLine, pk=pk, count__company=request.company)
                S.decide_adjustment(u, line, approve, comment)
            elif kind == "scrap":
                scrap = get_object_or_404(_co(request, Scrap), pk=pk)
                if approve:
                    S.approve_scrap(u, scrap)
                else:
                    S.reject_scrap(u, scrap, comment)
            messages.success(request, "Decision recorded.")
        except ValidationError as e:
            _err(request, e)
        return redirect(request.path)
    lines = StockCountLine.objects.filter(
        count__company=request.company, state=StockCountLine.AWAITING).select_related(
        "count", "product", "lot", "location", "reason") if u.has_role("gm") else []
    scraps = _co(request, Scrap).filter(state=Scrap.PENDING).select_related(
        "product", "lot", "reason", "requested_by", "gm_approved_by", "qa_approved_by")
    return render(request, "inventory/approvals.html", {"lines": lines, "scraps": scraps})


# ---------------------------------------------------------------------------
# Write-offs
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def scraps(request):
    qs = _co(request, Scrap).select_related("product", "lot", "reason", "requested_by")
    return table_view(request, "Write-offs", qs, [
        Col("Reference", "name", link=lambda o: o.get_absolute_url()),
        Col("Product", "product.name"), Col("Lot", "lot.name"),
        Col("Quantity", "quantity", fmt="qty"), Col("Reason", "reason"),
        Col("Value at cost", lambda o: o.value or o.estimated_value, fmt="money", total=True),
        Col("Disposal cost", "disposal_cost", fmt="money", total=True),
        Col("Requested", "requested_at", fmt="date"), Col("By", "requested_by"),
        Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", Scrap.STATES),
                Filter("date_from", "From", kind="date_from",
                       apply=lambda qs, v: qs.filter(requested_at__date__gte=v))],
        search=["name", "product__name", "lot__name"],
        new_url="/inventory/scraps/new/" if request.user.has_role(*R.SCRAP_REQUEST) else None,
        new_label="Request a write-off")


@role_required(*R.SCRAP_REQUEST)
def scrap_new(request):
    form = F_.ScrapForm(request.POST or None, company=request.company)
    lot = _co(request, Lot).filter(pk=request.GET.get("lot") or 0).first()
    if lot and request.method == "GET":
        form.initial.update(product=lot.product_id, lot=lot.pk)
        q = lot.quants().first()
        if q:
            form.initial.update(location=q.location_id, quantity=q.available)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            s = S.request_scrap(request.user, request.company, d["product"], d["quantity"],
                                d["location"], reason=d["reason"], lot=d["lot"],
                                disposal_method=d["disposal_method"], notes=d["notes"])
            messages.success(request, f"Write-off {s} requested. It needs General Manager and "
                                      f"QA approval.")
            return redirect(s.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": "Request a write-off", "form": form, "back": "/inventory/scraps/",
        "intro": "Expired, damaged, rejected or recalled stock. The quantity is blocked at once "
                 "and posted after both the General Manager and QA approve."})


@role_required(*R.VIEW)
def scrap_detail(request, pk):
    s = get_object_or_404(_co(request, Scrap).select_related("product", "lot", "location"),
                          pk=pk)
    u = request.user
    disposal = None
    if s.state == Scrap.APPROVED and u.has_role(*R.SCRAP_REQUEST):
        disposal = F_.DisposalForm(request.POST or None)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "approve" and u.has_role(*R.APPROVE):
                S.approve_scrap(u, s)
            elif action == "reject" and u.has_role(*R.APPROVE):
                S.reject_scrap(u, s, request.POST.get("comment", "").strip())
            elif action == "resubmit" and u.has_role(*R.SCRAP_REQUEST):
                S.resubmit_scrap(u, s)
            elif action == "cancel" and u.has_role(*R.SCRAP_REQUEST):
                S.cancel_scrap(u, s)
            elif action == "dispose" and disposal is not None and disposal.is_valid():
                d = disposal.cleaned_data
                S.record_disposal(u, s, d["disposal_date"], d["disposal_cost"],
                                  d["certificate_ref"])
            return redirect(s.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "inventory/scrap.html", {
        "s": s, "disposal": disposal, "can_approve": u.has_role(*R.APPROVE),
        "can_request": u.has_role(*R.SCRAP_REQUEST)})


# ---------------------------------------------------------------------------
# Recalls
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def recalls(request):
    qs = _co(request, Recall).select_related("product").annotate(n=Count("lots"))
    return table_view(request, "Recalls", qs, [
        Col("Recall", "name", link=lambda o: o.get_absolute_url()),
        Col("Product", "product.name"), Col("Lots", "n", align="end"),
        Col("Source", "get_source_display"), Col("Reference", "authority_ref"),
        Col("Opened", "created_at", fmt="date"), Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", Recall.STATES)], search=["name", "product__name"],
        new_url="/inventory/recalls/new/" if request.user.has_role(*R.RECALL) else None,
        new_label="Start a recall")


@role_required(*R.RECALL)
def recall_new(request):
    product = _co(request, Product).filter(pk=request.GET.get("product") or
                                           request.POST.get("product") or 0).first()
    form = F_.RecallForm(request.POST or None, company=request.company, product=product)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            r = S.create_recall(request.user, request.company, d["product"], list(d["lots"]),
                                reason=d["reason"], source=d["source"],
                                authority_ref=d["authority_ref"])
            messages.success(request, f"Recall {r} started: the lots are blocked.")
            return redirect(r.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    if product is None:
        form.fields["lots"].help_text = "Choose the product and press Filter lots first."
    return render(request, "inventory/recall_new.html", {"form": form, "product": product})


@role_required(*R.VIEW)
def recall_detail(request, pk):
    r = get_object_or_404(_co(request, Recall).select_related("product"), pk=pk)
    u = request.user
    if request.method == "POST" and u.has_role(*R.RECALL):
        try:
            if request.POST.get("action") == "quarantine":
                ps = S.quarantine_recalled_stock(u, r)
                messages.success(request, f"Moved to quarantine: {', '.join(p.name for p in ps)}")
            elif request.POST.get("action") == "close":
                S.close_recall(u, r, request.POST.get("note", "").strip())
        except ValidationError as e:
            _err(request, e)
        return redirect(r.get_absolute_url())
    customers = defaultdict(lambda: [Decimal(0), Decimal(0), []])
    for lot in r.lots.all():
        for partner, v in S.trace(lot)["customers"]:
            c = customers[partner]
            c[0] += v["delivered"]
            c[1] += v["returned"]
            c[2] += [f"{lot.name}: {x}" for x in v["refs"]]
    rows = [(p, d, rt, refs) for p, (d, rt, refs) in customers.items()]
    if request.GET.get("export") == "xlsx":
        from core.exports import excel_response
        return excel_response(f"{r.name.replace('/', '-')}-customers.xlsx",
                              f"Recall {r}: customers", [{
                                  "title": "Customers", "headers": ["Customer", "Delivered",
                                                                    "Returned", "Deliveries"],
                                  "rows": [[str(p or "—"), d, rt, ", ".join(refs)]
                                           for p, d, rt, refs in rows]}], request)
    lots = [(lt, lt.qty_on_hand) for lt in r.lots.all()]
    return render(request, "inventory/recall.html", {"r": r, "rows": rows, "lots": lots,
                                                     "can": u.has_role(*R.RECALL)})


# ---------------------------------------------------------------------------
# Valuation, landed costs, ageing
# ---------------------------------------------------------------------------
@role_required(*R.VALUATION)
def valuation(request):
    c = request.company
    at = request.GET.get("at")
    layers = ValuationLayer.objects.filter(company=c)
    if at:
        layers = layers.filter(date__date__lte=at)
    agg = layers.values("product").annotate(q=Sum("quantity"), v=Sum("value")).filter(
        Q(q__gt=0) | ~Q(v=0))
    products = {p.pk: p for p in Product.objects.filter(pk__in=[a["product"] for a in agg])
                .select_related("category")}
    rows = sorted(({"product": products[a["product"]], "qty": a["q"], "value": a["v"],
                    "unit": a["v"] / a["q"] if a["q"] else None} for a in agg),
                  key=lambda r: r["product"].name)

    class Row(dict):
        __getattr__ = dict.get

    return table_view(request, "Stock valuation", [Row(r) for r in rows], [
        Col("Product", lambda o: o["product"].name,
            link=lambda o: f"/inventory/products/{o['product'].pk}/"),
        Col("Category", lambda o: o["product"].category),
        Col("Costing", lambda o: o["product"].category.get_cost_method_display()),
        Col("Quantity", lambda o: o["qty"], fmt="qty"),
        Col("Unit cost", lambda o: o["unit"], fmt="money"),
        Col("Value", lambda o: o["value"], fmt="money", total=True),
    ], filters=[Filter("at", "Valuation at", kind="date_to", apply=lambda qs, v: qs)],
        intro=f"Stock value from valuation layers, in {c.currency}. FIFO or average cost per "
              f"product category; landed costs included.",
        extra={"recent": ValuationLayer.objects.filter(company=c).select_related(
            "product").order_by("-date", "-id")[:20]},
        template="inventory/valuation.html")


@role_required(*R.LANDED)
def landed_costs(request):
    qs = _co(request, LandedCost).select_related("vendor")
    return table_view(request, "Landed costs", qs, [
        Col("Reference", "name", link=lambda o: o.get_absolute_url()),
        Col("Date", "date", fmt="date"), Col("Vendor", "vendor"),
        Col("Document", "reference"), Col("Split", "get_split_method_display"),
        Col("Amount", "total", fmt="money", total=True), Col("Status", "state", fmt="badge"),
    ], filters=[Filter("state", "Status", LandedCost.STATES)],
        new_url="/inventory/landed-costs/new/", new_label="New landed cost")


@role_required(*R.LANDED)
def landed_cost_edit(request, pk=None):
    lc = get_object_or_404(_co(request, LandedCost), pk=pk) if pk else None
    if lc and lc.state != LandedCost.DRAFT:
        return redirect(lc.get_absolute_url())
    data = request.POST if request.method == "POST" else None
    form = F_.LandedCostForm(data, instance=lc, company=request.company)
    if lc is None:
        form.instance.company = request.company
    lines = F_.LandedCostLineFormSet(data, instance=form.instance, prefix="lc")
    if data and form.is_valid() and lines.is_valid():
        obj = form.save(commit=False)
        if lc is None:
            obj.name = S.Sequence.next(request.company, "landed-cost", prefix="LC/{year}/")
            obj.created_by = request.user
        obj.save()
        form.save_m2m()
        lines.instance = obj
        lines.save()
        audit(request.user, "update" if lc else "create", f"Saved landed cost {obj}", obj.name,
              request=request)
        return redirect(obj.get_absolute_url())
    return render(request, "core/form.html", {
        "title": f"Landed cost {lc}" if lc else "New landed cost", "form": form,
        "formsets": [{"title": "Costs", "formset": lines}], "back": "/inventory/landed-costs/",
        "intro": "Freight, insurance, customs duty and clearance charges of an import, split "
                 "over the receipts they belong to."})


@role_required(*R.LANDED)
def landed_cost_detail(request, pk):
    lc = get_object_or_404(_co(request, LandedCost), pk=pk)
    if request.method == "POST" and request.POST.get("action") == "post":
        try:
            S.post_landed_cost(request.user, lc)
            messages.success(request, f"{lc} posted.")
        except ValidationError as e:
            _err(request, e)
        return redirect(lc.get_absolute_url())
    return render(request, "inventory/landed_cost.html", {
        "lc": lc, "lines": lc.lines.all(), "pickings": lc.pickings.all(),
        "allocations": lc.allocations.select_related("move__product")})


@role_required(*R.VIEW)
def ageing(request):
    wh = _co(request, Warehouse).filter(pk=request.GET.get("warehouse") or 0).first()
    data = S.stock_ageing(request.company, wh)
    headers = ["Product"] + [f"{b[2]} {k}" for b in S.AGE_BANDS for k in ("qty", "value")]
    if request.GET.get("export") == "xlsx":
        from core.exports import excel_response
        return excel_response("stock-ageing.xlsx", "Stock ageing", [{
            "title": "Stock ageing", "headers": headers,
            "rows": [[p.name] + list(v) for p, v in data]}], request)
    totals = [sum((v[i] for _, v in data), Decimal(0)) for i in range(len(S.AGE_BANDS) * 2)]
    return render(request, "inventory/ageing.html", {
        "data": data, "bands": S.AGE_BANDS, "totals": totals, "warehouse": wh,
        "warehouses": _co(request, Warehouse)})


# ---------------------------------------------------------------------------
# Warehouses and locations
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def warehouses(request):
    qs = _co(request, Warehouse)
    return table_view(request, "Warehouses", qs, [
        Col("Warehouse", "name", link=lambda o: o.get_absolute_url()),
        Col("Code", "code"), Col("Region", "region"), Col("Address", "address"),
        Col("Active", "is_active", fmt="bool"),
    ], new_url="/inventory/warehouses/new/" if request.user.has_role(*R.CONFIG) else None,
        new_label="New warehouse", export=False)


@role_required(*R.CONFIG)
def warehouse_new(request):
    form = F_.WarehouseForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            wh = S.create_warehouse(request.company, d["name"], d["code"], request.user,
                                    address=d["address"], region=d["region"],
                                    frozen=d["frozen"])
            messages.success(request, f"Warehouse {wh} created with its standard locations.")
            return redirect(wh.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": "New warehouse", "form": form, "back": "/inventory/warehouses/",
        "intro": "Creates Stock, Cold room (2–8 °C), Quarantine and Cold quarantine "
                 "locations, and a freezer if ticked."})


@role_required(*R.VIEW)
def warehouse_detail(request, pk):
    wh = get_object_or_404(_co(request, Warehouse), pk=pk)
    locs = wh.locations.exclude(usage=Location.VIEW).annotate(
        qty=Sum("quants__quantity"))
    return render(request, "inventory/warehouse.html", {
        "wh": wh, "locations": locs, "can_edit": request.user.has_role(*R.CONFIG)})


@role_required(*R.VIEW)
def locations(request):
    qs = _co(request, Location).select_related("warehouse").annotate(
        qty=Sum("quants__quantity"))
    return table_view(request, "Locations", qs, [
        Col("Location", "full_name", link=lambda o: o.get_absolute_url()),
        Col("Usage", "get_usage_display"), Col("Storage", "get_storage_display"),
        Col("Quarantine", "is_quarantine", fmt="bool"), Col("Capacity", "capacity", fmt="qty"),
        Col("Stock", "qty", fmt="qty"), Col("Active", "is_active", fmt="bool"),
    ], filters=[Filter("usage", "Usage", Location.USAGES),
                Filter("warehouse", "Warehouse", _warehouse_choices(request))],
        search=["name"], export=False,
        new_url="/inventory/locations/new/" if request.user.has_role(*R.CONFIG) else None,
        new_label="New location")


@role_required(*R.VIEW)
def location_detail(request, pk):
    loc = get_object_or_404(_co(request, Location), pk=pk)
    if not request.user.has_role(*R.CONFIG):
        return redirect(f"/inventory/stock/?q=&warehouse={loc.warehouse_id or ''}")
    return location_edit(request, pk)


@role_required(*R.CONFIG)
def location_edit(request, pk=None):
    loc = get_object_or_404(_co(request, Location), pk=pk) if pk else None
    form = F_.LocationForm(request.POST or None, instance=loc, company=request.company)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.company = request.company
        if obj.warehouse and not obj.parent:
            obj.parent = obj.warehouse.view_location
        obj.save()
        audit(request.user, "update" if loc else "create", f"Saved location {obj}",
              f"LOC-{obj.pk}", request=request)
        messages.success(request, "Location saved.")
        return redirect("/inventory/locations/")
    return render(request, "core/form.html", {
        "title": f"Location {loc}" if loc else "New location", "form": form,
        "back": "/inventory/locations/"})
