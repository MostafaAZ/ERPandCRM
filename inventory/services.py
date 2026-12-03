"""Inventory business logic.

Adapted from the Theis prototype (``inventory/services.py``): storage rules,
QA inspection and receipt, FEFO allocation, the blind count workflow, the
expiry scan, the near-expiry offer and the write-off with dual approval. It is
generalised: thresholds are business rules per company, stock is held per lot
and location, and every change is a validated move line.

Functions that change stock run in a transaction, write move lines (the moves
history) and audit entries. Errors a user can fix are ``ValidationError``.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from core.models import ReasonCode, Sequence
from core.rules import rule, rule_int
from core.services import audit, notify, notify_roles
from products.models import ProductCategory, StorageCondition

from .models import (ExpiryAlert, LandedCost, LandedCostAllocation, Location, Lot, MoveLine,
                     NearExpiryOffer, Picking, QualityCheck, Quant, Recall, Scrap, StockCount,
                     StockCountLine, StockMove, ValuationLayer, Warehouse)
from .signals import picking_done, stock_valued

ZERO = Decimal(0)
CENT = Decimal("0.01")


def money(v):
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


def D(v):
    return v if isinstance(v, Decimal) else Decimal(str(v or 0))


# ---------------------------------------------------------------------------
# Warehouses and locations
# ---------------------------------------------------------------------------
VIRTUAL = [(Location.VENDOR, "Vendors"), (Location.CUSTOMER, "Customers"),
           (Location.LOSS, "Inventory adjustment"), (Location.SCRAP, "Scrap"),
           (Location.TRANSIT, "Transit")]


def virtual_location(company, usage):
    """The company's virtual location of a usage (vendor, customer...)."""
    loc = Location.objects.filter(company=company, usage=usage, warehouse=None,
                                  parent=None).first()
    if loc is None:
        loc = Location.objects.create(company=company, usage=usage,
                                      name=dict(VIRTUAL)[usage])
    return loc


@transaction.atomic
def create_warehouse(company, name, code, user=None, *, address="", region=None, frozen=False):
    """A warehouse with its standard locations: Stock (ambient), Cold room
    (2–8 °C), optional Freezer, Quarantine and Cold quarantine (QA hold)."""
    code = code.upper()
    if Warehouse.objects.filter(company=company, code=code).exists():
        raise ValidationError(f"A warehouse with code {code} already exists.")
    wh = Warehouse.objects.create(company=company, name=name, code=code, address=address,
                                  region=region)
    view = Location.objects.create(company=company, warehouse=wh, name=code,
                                   usage=Location.VIEW)

    def loc(n, storage=StorageCondition.AMBIENT, quarantine=False):
        return Location.objects.create(company=company, warehouse=wh, parent=view, name=n,
                                       storage=storage, is_quarantine=quarantine)

    wh.view_location = view
    wh.stock_location = loc("Stock")
    wh.cold_location = loc("Cold room", StorageCondition.REFRIGERATED)
    if frozen:
        wh.frozen_location = loc("Freezer", StorageCondition.FROZEN)
    wh.quarantine_location = loc("Quarantine", quarantine=True)
    wh.cold_quarantine_location = loc("Cold quarantine", StorageCondition.REFRIGERATED, True)
    wh.save()
    for usage, _ in VIRTUAL:
        virtual_location(company, usage)
    audit(user, "create", f"Created warehouse {wh}", f"WH-{wh.pk}", company=company)
    return wh


def storage_compatible(product_storage, location_storage):
    """Theis FR-11, generalised: cold-chain stock only goes to a location
    with the same condition; cool stock to cool or refrigerated; ambient
    stock anywhere except a freezer."""
    S = StorageCondition
    if product_storage == S.AMBIENT:
        return location_storage != S.FROZEN
    if product_storage == S.COOL:
        return location_storage in (S.COOL, S.REFRIGERATED)
    return product_storage == location_storage


def check_storage(product, location):
    if location.usage == Location.INTERNAL and not storage_compatible(product.storage,
                                                                       location.storage):
        raise ValidationError(
            f"{product.name} needs {product.get_storage_display().lower()} storage and cannot "
            f"go to {location} ({location.get_storage_display().lower()}).")


def locations_within(location):
    """The location and every location below it."""
    ids, frontier = [location.pk], [location.pk]
    while frontier:
        frontier = list(Location.objects.filter(parent_id__in=frontier).values_list("pk",
                                                                                    flat=True))
        ids += frontier
    return ids


# ---------------------------------------------------------------------------
# Lots and shelf life
# ---------------------------------------------------------------------------
def min_sale_days(product, company=None):
    if product.min_shelf_life_on_sale_days is not None:
        return product.min_shelf_life_on_sale_days
    return rule_int("min_sellable_days", company or product.company)


def min_receipt_days(product, company=None):
    if product.min_shelf_life_on_receipt_days is not None:
        return product.min_shelf_life_on_receipt_days
    if product.shelf_life_days:
        pct = rule("min_receipt_shelf_life_pct", company or product.company)
        return int(product.shelf_life_days * pct / 100)
    return None


def validate_lot_dates(product, expiry_date, manufacture_date=None, on=None):
    """Theis FR-08: expiry required for expiry-tracked products, not before
    manufacture, not in the past."""
    on = on or timezone.localdate()
    if product.use_expiry and expiry_date is None:
        raise ValidationError(f"{product.name} is tracked by expiry date: enter the expiry "
                              f"date of every lot.")
    if expiry_date and manufacture_date and expiry_date < manufacture_date:
        raise ValidationError("The expiry date cannot be earlier than the manufacture date.")
    if manufacture_date and manufacture_date > on:
        raise ValidationError("The manufacture date cannot be in the future.")
    if expiry_date and expiry_date < on:
        raise ValidationError(f"Lot expiring on {expiry_date:%d %b %Y} is already expired.")


def get_or_create_lot(company, product, name, *, expiry_date=None, manufacture_date=None,
                      vendor=None, country=None, check_dates=True):
    name = (name or "").strip()
    if not name:
        raise ValidationError(f"{product.name} is tracked by lot: enter a lot number.")
    lot = Lot.objects.filter(product=product, name=name).first()
    if lot:
        if expiry_date and lot.expiry_date and lot.expiry_date != expiry_date:
            raise ValidationError(f"Lot {name} of {product.name} already exists with expiry "
                                  f"{lot.expiry_date:%d %b %Y}.")
        return lot
    if check_dates:
        validate_lot_dates(product, expiry_date, manufacture_date)
    return Lot.objects.create(company=company, product=product, name=name,
                              expiry_date=expiry_date, manufacture_date=manufacture_date,
                              vendor=vendor, country_of_origin=country)


def stock_on_hand(company, product, location=None, sellable=False):
    qs = Quant.objects.filter(company=company, product=product,
                              location__usage=Location.INTERNAL)
    if location is not None:
        qs = qs.filter(location_id__in=locations_within(location))
    if sellable:
        qs = qs.filter(location__is_quarantine=False)
    return qs.aggregate(t=Sum("quantity"))["t"] or ZERO


# ---------------------------------------------------------------------------
# FEFO availability and reservation (Theis FR-14, UC-09)
# ---------------------------------------------------------------------------
def sellable_quants(company, product, location=None, min_days=None, on=None):
    """Quants that may be reserved for a sale, earliest expiry first: in a
    non-quarantine internal location, not under count, lot not blocked or
    recalled, and with more than ``min_days`` of shelf life left."""
    on = on or timezone.localdate()
    if min_days is None:
        min_days = min_sale_days(product, company)
    qs = Quant.objects.filter(company=company, product=product, quantity__gt=F("reserved"),
                              location__usage=Location.INTERNAL,
                              location__is_quarantine=False, counting__isnull=True)
    if location is not None:
        qs = qs.filter(location_id__in=locations_within(location))
    if product.tracking != product.NONE:
        qs = qs.filter(lot__isnull=False, lot__hold=Lot.OK)
        if product.use_expiry:
            qs = qs.filter(lot__expiry_date__gte=on + timedelta(days=min_days))
    return qs.select_related("lot", "location").order_by(
        F("lot__expiry_date").asc(nulls_last=True), "in_date", "id")


def fefo_plan(company, product, quantity, location=None, min_days=None):
    """Theis ``fefo_allocate``: ``([(quant, qty)], shortfall)``."""
    plan, remaining = [], D(quantity)
    for q in sellable_quants(company, product, location, min_days):
        if remaining <= 0:
            break
        take = min(q.available, remaining)
        if take > 0:
            plan.append((q, take))
            remaining -= take
    return plan, max(ZERO, remaining)


def available_to_sell(company, product, location=None, min_days=None):
    return sum((q.available for q in sellable_quants(company, product, location, min_days)),
               ZERO)


def _move_quants(move):
    """Quants a non-sale move may take from (internal moves, returns to
    vendor, scrap, recall quarantine): any internal stock in the source,
    quarantine included, except stock frozen for a count."""
    qs = Quant.objects.filter(company=move.company, product=move.product,
                              quantity__gt=F("reserved"), counting__isnull=True,
                              location_id__in=locations_within(move.location_src),
                              location__usage=Location.INTERNAL)
    if move.restrict_lot_id:
        qs = qs.filter(lot_id=move.restrict_lot_id)
    return qs.select_related("lot", "location").order_by(
        F("lot__expiry_date").asc(nulls_last=True), "in_date", "id")


def _is_sale(move):
    return move.picking_id is not None and move.picking.kind == Picking.DELIVERY


@transaction.atomic
def reserve_move(move):
    """Reserve stock for an outgoing move: FEFO for deliveries, with the
    move's required shelf life when longer than the product's minimum."""
    if move.state in (StockMove.DONE, StockMove.CANCELLED):
        return move
    if move.location_src.usage not in (Location.INTERNAL, Location.VIEW):
        move.state = StockMove.ASSIGNED
        move.save(update_fields=["state"])
        return move
    needed = move.quantity - move.quantity_reserved
    if needed > 0:
        if _is_sale(move):
            min_days = max(min_sale_days(move.product, move.company),
                           move.required_shelf_days or 0)
            quants = sellable_quants(move.company, move.product, move.location_src, min_days)
            if move.restrict_lot_id:
                quants = quants.filter(lot_id=move.restrict_lot_id)
        else:
            quants = _move_quants(move)
        for q in quants:
            if needed <= 0:
                break
            q = Quant.objects.select_for_update().get(pk=q.pk)
            take = min(q.available, needed)
            if take <= 0:
                continue
            q.reserved += take
            q.save(update_fields=["reserved"])
            MoveLine.objects.create(move=move, company=move.company, product=move.product,
                                    lot=q.lot, location_src=q.location,
                                    location_dest=move.location_dest, quantity=take)
            needed -= take
    reserved = move.quantity_reserved
    move.state = (StockMove.ASSIGNED if reserved >= move.quantity else
                  StockMove.PARTIAL if reserved > 0 else StockMove.WAITING)
    move.save(update_fields=["state"])
    return move


@transaction.atomic
def unreserve_move(move):
    for line in move.lines.filter(done=False):
        if line.location_src.usage == Location.INTERNAL:
            Quant.objects.filter(product=line.product, lot=line.lot,
                                 location=line.location_src).update(
                reserved=F("reserved") - line.quantity)
        line.delete()
    if move.state not in (StockMove.DONE, StockMove.CANCELLED):
        move.state = StockMove.WAITING
        move.save(update_fields=["state"])


def _update_picking_state(picking):
    if picking.state in (Picking.DONE, Picking.CANCELLED):
        return picking
    states = {m.state for m in picking.moves.exclude(state=StockMove.CANCELLED)}
    if not states:
        picking.state = Picking.DRAFT
    elif states <= {StockMove.ASSIGNED}:
        picking.state = Picking.READY
    elif StockMove.ASSIGNED in states or StockMove.PARTIAL in states:
        picking.state = Picking.READY
    elif states <= {StockMove.DRAFT}:
        picking.state = Picking.DRAFT
    else:
        picking.state = Picking.WAITING
    picking.save(update_fields=["state"])
    return picking


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------
def default_locations(company, kind, warehouse, product=None):
    """Source and destination for a transfer kind in a warehouse."""
    vendor = virtual_location(company, Location.VENDOR)
    customer = virtual_location(company, Location.CUSTOMER)
    if kind == Picking.RECEIPT:
        dest = warehouse.quarantine_for(product) if product else warehouse.quarantine_location
        return vendor, dest
    if kind == Picking.DELIVERY:
        return warehouse.view_location, customer
    if kind == Picking.RETURN_IN:
        dest = warehouse.quarantine_for(product) if product else warehouse.quarantine_location
        return customer, dest
    if kind == Picking.RETURN_OUT:
        return warehouse.view_location, vendor
    return warehouse.stock_location, warehouse.stock_location


@transaction.atomic
def create_picking(company, kind, warehouse, lines, *, user=None, partner=None, origin="",
                   scheduled_date=None, location_src=None, location_dest=None, note="",
                   confirm=True, return_of=None, recall=None):
    """Create a transfer. ``lines``: dicts with ``product``, ``quantity`` and
    optionally ``price_unit`` (company currency), ``lot`` (restrict to a
    lot), ``location_src``, ``location_dest``, ``required_shelf_days``,
    ``origin_move`` and any extra ``StockMove`` field (e.g. a purchase line).
    Returns the picking; outgoing moves are reserved when ``confirm``."""
    src, dest = default_locations(company, kind, warehouse)
    src, dest = location_src or src, location_dest or dest
    prefix = Picking.PREFIX[kind]
    name = Sequence.next(company, f"picking-{kind}-{warehouse.code}",
                         prefix=f"{warehouse.code}/{prefix}/")
    picking = Picking.objects.create(
        company=company, name=name, kind=kind, warehouse=warehouse, partner=partner,
        location_src=src, location_dest=dest, origin=origin, note=note, created_by=user,
        scheduled_date=scheduled_date or timezone.localdate(), return_of=return_of,
        recall=recall)
    for line in lines:
        add_move(picking, user=user, **line)
    if confirm:
        confirm_picking(picking)
    audit(user, "create", f"Created {picking.get_kind_display().lower()} {picking}",
          picking.name, company=company)
    return picking


def add_move(picking, product, quantity, user=None, price_unit=None, lot=None,
             location_src=None, location_dest=None, **extra):
    quantity = D(quantity)
    if quantity <= 0:
        raise ValidationError("Quantities must be greater than zero.")
    if product.product_type != product.GOODS:
        raise ValidationError(f"{product.name} is not a stock-tracked product.")
    src, dest = location_src or picking.location_src, location_dest or picking.location_dest
    if location_dest is None and picking.kind in (Picking.RECEIPT, Picking.RETURN_IN):
        dest = picking.warehouse.quarantine_for(product)
    return StockMove.objects.create(
        company=picking.company, picking=picking, product=product, quantity=quantity,
        location_src=src, location_dest=dest, reference=picking.name, price_unit=price_unit,
        restrict_lot=lot, created_by=user, customer=picking.partner
        if picking.kind == Picking.DELIVERY else None, **extra)


@transaction.atomic
def confirm_picking(picking):
    for move in picking.moves.filter(state__in=[StockMove.DRAFT, StockMove.WAITING,
                                                StockMove.PARTIAL]):
        if picking.is_incoming:
            move.state = StockMove.ASSIGNED
            move.save(update_fields=["state"])
        else:
            reserve_move(move)
    return _update_picking_state(picking)


def check_availability(picking):
    return confirm_picking(picking)


@transaction.atomic
def set_receipt_lots(move, rows, user=None):
    """Lots received on an incoming move: ``rows`` are dicts with
    ``lot_name``, ``quantity``, ``expiry_date`` and ``manufacture_date``.
    Replaces the lines not yet done."""
    product = move.product
    move.lines.filter(done=False).delete()
    for r in rows:
        qty = D(r.get("quantity"))
        if qty <= 0:
            continue
        lot_name = (r.get("lot_name") or "").strip()
        if product.tracking != product.NONE:
            if not lot_name:
                raise ValidationError(f"Enter a lot number for every line of {product.name}.")
            existing = Lot.objects.filter(product=product, name=lot_name).first()
            if existing is None:
                validate_lot_dates(product, r.get("expiry_date"), r.get("manufacture_date"))
            elif r.get("expiry_date") and existing.expiry_date \
                    and existing.expiry_date != r["expiry_date"]:
                raise ValidationError(f"Lot {lot_name} already exists with expiry "
                                      f"{existing.expiry_date:%d %b %Y}.")
        MoveLine.objects.create(move=move, company=move.company, product=product,
                                location_src=move.location_src,
                                location_dest=move.location_dest, quantity=qty,
                                lot_name=lot_name, expiry_date=r.get("expiry_date"),
                                manufacture_date=r.get("manufacture_date"),
                                lot=Lot.objects.filter(product=product, name=lot_name).first())
    return move


def _apply_line(line, user, now):
    """Move a line's quantity between quants (internal locations only)."""
    product, qty = line.product, line.quantity
    if line.location_src.usage == Location.INTERNAL:
        q = Quant.objects.select_for_update().filter(product=product, lot=line.lot,
                                                     location=line.location_src).first()
        if q is None or q.quantity < qty:
            raise ValidationError(f"Not enough {product.name} "
                                  f"{'lot ' + line.lot.name if line.lot else ''} in "
                                  f"{line.location_src} to move {qty}.")
        if q.counting_id:
            raise ValidationError(f"{product.name} lot {line.lot} in {line.location_src} is "
                                  f"frozen for count {q.counting}.")
        q.quantity -= qty
        q.reserved = max(ZERO, q.reserved - qty)
        q.save(update_fields=["quantity", "reserved"])
        in_date = q.in_date
    else:
        in_date = now
    if line.location_dest.usage == Location.INTERNAL:
        check_storage(product, line.location_dest)
        q, created = Quant.objects.select_for_update().get_or_create(
            company=line.company, product=product, lot=line.lot, location=line.location_dest,
            defaults={"in_date": in_date})
        if q.counting_id:
            raise ValidationError(f"{line.location_dest} is being counted ({q.counting}).")
        if not created and q.quantity <= 0:
            q.in_date = in_date
        q.quantity += qty
        q.save(update_fields=["quantity", "in_date"])
    line.done, line.date, line.user = True, now, user
    line.save(update_fields=["done", "date", "user"])


@transaction.atomic
def validate_picking(user, picking, create_backorder=True):
    """Validate a transfer: done quantities are the move lines (lots entered
    on receipts, reserved lots on outgoing transfers)."""
    picking = Picking.objects.select_for_update().get(pk=picking.pk)
    if picking.state in (Picking.DONE, Picking.CANCELLED):
        raise ValidationError("This transfer is already done or cancelled.")
    if picking.needs_cold_chain_check and not picking.cold_chain_checked:
        raise ValidationError("Confirm the cold-chain packaging check before validating "
                              "this delivery.")
    now = timezone.now()
    moves = list(picking.moves.exclude(state__in=[StockMove.DONE, StockMove.CANCELLED])
                 .select_related("product", "location_src", "location_dest"))
    if not any(m.lines.filter(done=False).exists() for m in moves):
        raise ValidationError("Nothing to validate: enter the lots received or check "
                              "availability first.")
    leftovers = []
    for move in moves:
        lines = list(move.lines.filter(done=False).select_related("lot", "location_src",
                                                                    "location_dest"))
        done_qty = sum((ln.quantity for ln in lines), ZERO)
        if done_qty > move.quantity and picking.kind not in (Picking.RECEIPT,):
            raise ValidationError(f"More {move.product.name} than requested.")
        for line in lines:
            if line.lot_id is None and move.product.tracking != move.product.NONE:
                line.lot = get_or_create_lot(
                    move.company, move.product, line.lot_name, expiry_date=line.expiry_date,
                    manufacture_date=line.manufacture_date, vendor=picking.partner
                    if picking.kind == Picking.RECEIPT else None)
                line.save(update_fields=["lot"])
            _apply_line(line, user, now)
        if done_qty < move.quantity:
            leftovers.append((move, move.quantity - done_qty))
        if done_qty > 0:
            move.quantity = done_qty
            move.state, move.date = StockMove.DONE, now
            move.save(update_fields=["quantity", "state", "date"])
            value_move(move)
        else:
            move.state = StockMove.CANCELLED
            move.save(update_fields=["state"])
    if leftovers and create_backorder:
        back = Picking.objects.create(
            company=picking.company, kind=picking.kind, warehouse=picking.warehouse,
            name=Sequence.next(picking.company,
                               f"picking-{picking.kind}-{picking.warehouse.code}",
                               prefix=f"{picking.warehouse.code}/{Picking.PREFIX[picking.kind]}/"),
            partner=picking.partner, location_src=picking.location_src,
            location_dest=picking.location_dest, origin=picking.origin, backorder_of=picking,
            scheduled_date=picking.scheduled_date, created_by=user, return_of=picking.return_of)
        for move, qty in leftovers:
            new = StockMove.objects.get(pk=move.pk)
            new.pk, new.picking, new.quantity, new.state = None, back, qty, StockMove.DRAFT
            new.reference = back.name
            new.save()
        confirm_picking(back)
    picking.state, picking.done_at, picking.validated_by = Picking.DONE, now, user
    picking.save(update_fields=["state", "done_at", "validated_by"])
    if picking.kind in (Picking.RECEIPT, Picking.RETURN_IN):
        _create_quality_checks(picking)
    audit(user, "stock", f"Validated {picking.get_kind_display().lower()} {picking}",
          picking.name, new=", ".join(f"{m.product.sku}:{m.quantity_done}" for m in moves),
          company=picking.company)
    picking_done.send(sender=Picking, picking=picking)
    return picking


@transaction.atomic
def cancel_picking(user, picking):
    if picking.state == Picking.DONE:
        raise ValidationError("A done transfer cannot be cancelled; return it instead.")
    for move in picking.moves.all():
        unreserve_move(move)
        move.state = StockMove.CANCELLED
        move.save(update_fields=["state"])
    picking.state = Picking.CANCELLED
    picking.save(update_fields=["state"])
    audit(user, "cancel", f"Cancelled transfer {picking}", picking.name, company=picking.company)
    return picking


@transaction.atomic
def move_stock(user, company, product, quantity, location_src, location_dest, *, lot=None,
               reference="", price_unit=None, origin_move=None):
    """A standalone, immediately validated move (adjustments, scrap, QA
    release). Takes the given lot, or FEFO lots when none is given."""
    quantity = D(quantity)
    move = StockMove.objects.create(
        company=company, product=product, quantity=quantity, location_src=location_src,
        location_dest=location_dest, reference=reference, restrict_lot=lot,
        price_unit=price_unit, origin_move=origin_move, created_by=user)
    if location_src.usage == Location.INTERNAL:
        reserve_move(move)
        if move.quantity_reserved < quantity:
            unreserve_move(move)
            raise ValidationError(f"Only {move.quantity_reserved:g} of {product.name} "
                                  f"{'lot ' + lot.name if lot else ''} available in "
                                  f"{location_src}.")
    else:
        MoveLine.objects.create(move=move, company=company, product=product, lot=lot,
                                location_src=location_src, location_dest=location_dest,
                                quantity=quantity)
    now = timezone.now()
    for line in move.lines.filter(done=False).select_related("lot", "location_src",
                                                             "location_dest"):
        _apply_line(line, user, now)
    move.state, move.date = StockMove.DONE, now
    move.save(update_fields=["state", "date"])
    value_move(move)
    return move


@transaction.atomic
def create_return(user, picking, rows, recall=None, origin=""):
    """Create (and for customer returns, receive straight into quarantine) a
    return of done move lines: ``rows`` = [(move_line, qty)]."""
    if picking.kind == Picking.DELIVERY:
        kind, wh = Picking.RETURN_IN, picking.warehouse
        lines = [{"product": ln.product, "quantity": q, "origin_move": ln.move,
                  "location_dest": wh.quarantine_for(ln.product)} for ln, q in rows]
        ret = create_picking(picking.company, kind, wh, lines, user=user,
                               partner=picking.partner, origin=origin or picking.name,
                               return_of=picking, recall=recall)
        for (ln, q), move in zip(rows, ret.moves.order_by("id")):
            set_receipt_lots(move, [{"lot_name": ln.lot.name if ln.lot else "",
                                       "quantity": q}], user)
        return ret
    lines = [{"product": ln.product, "quantity": q, "lot": ln.lot, "origin_move": ln.move}
             for ln, q in rows]
    return create_picking(picking.company, Picking.RETURN_OUT, picking.warehouse, lines,
                            user=user, partner=picking.partner, origin=origin or picking.name,
                            return_of=picking)


# ---------------------------------------------------------------------------
# Valuation (FIFO and average) and landed costs
# ---------------------------------------------------------------------------
def _internal(loc):
    """Company-owned storage: an internal location or a warehouse view
    (deliveries start from the warehouse view and pick from its children)."""
    return loc.usage in (Location.INTERNAL, Location.VIEW)


def cost_method(product):
    return product.category.cost_method


def average_cost(company, product):
    agg = ValuationLayer.objects.filter(company=company, product=product,
                                        remaining_qty__gt=0).aggregate(
        q=Sum("remaining_qty"), v=Sum("remaining_value"))
    if agg["q"]:
        return agg["v"] / agg["q"]
    last = ValuationLayer.objects.filter(company=company, product=product, quantity__gt=0
                                         ).order_by("-date", "-id").first()
    return last.unit_cost if last else D(product.standard_cost)


def _move_kind(move):
    if move.picking_id:
        return move.picking.kind
    if move.location_dest.usage == Location.SCRAP or move.location_src.usage == Location.SCRAP:
        return "scrap"
    if Location.LOSS in (move.location_src.usage, move.location_dest.usage):
        return "adjustment"
    return "internal"


def value_move(move):
    """Create the valuation layer of a done move that enters or leaves the
    company's own storage, and tell accounting (``stock_valued``)."""
    src_in, dest_in = _internal(move.location_src), _internal(move.location_dest)
    if src_in == dest_in or move.product.product_type != move.product.GOODS:
        return None
    qty = move.quantity_done
    if qty <= 0:
        return None
    company, product = move.company, move.product
    lot = move.lines.filter(done=True).values_list("lot", flat=True).first()
    if dest_in:
        unit = move.price_unit
        if unit is None and move.origin_move_id:
            out = move.origin_move.layers.aggregate(q=Sum("quantity"), v=Sum("value"))
            unit = (out["v"] / out["q"]) if out["q"] else None
        if unit is None:
            unit = average_cost(company, product)
        unit = D(unit)
        value = money(unit * qty)
        layer = ValuationLayer.objects.create(
            company=company, product=product, move=move, lot_id=lot, date=move.date,
            quantity=qty, unit_cost=unit, value=value, remaining_qty=qty,
            remaining_value=value, description=move.reference or str(product))
        if cost_method(product) == ProductCategory.AVERAGE:
            product.standard_cost = average_cost(company, product).quantize(Decimal("0.0001"))
            product.save(update_fields=["standard_cost"])
    else:
        value = _consume_layers(company, product, qty)
        layer = ValuationLayer.objects.create(
            company=company, product=product, move=move, lot_id=lot, date=move.date,
            quantity=-qty, unit_cost=(value / qty).quantize(Decimal("0.000001")),
            value=-value, description=move.reference or str(product))
    stock_valued.send(sender=ValuationLayer, layer=layer, move=move, kind=_move_kind(move))
    return layer


def _consume_layers(company, product, qty):
    """Take ``qty`` out of the remaining incoming layers (oldest first) and
    return its value. FIFO values each part at its layer's remaining unit
    cost. Average values everything at the current average and spreads the
    remaining value evenly over what is left."""
    fifo = cost_method(product) == ProductCategory.FIFO
    layers = list(ValuationLayer.objects.select_for_update().filter(
        company=company, product=product, remaining_qty__gt=0).order_by("date", "id"))
    total_q = sum((lay.remaining_qty for lay in layers), ZERO)
    total_v = sum((lay.remaining_value for lay in layers), ZERO)
    avg = total_v / total_q if total_q else average_cost(company, product)
    remaining, value = qty, ZERO
    for lay in layers:
        if remaining <= 0:
            break
        take = min(lay.remaining_qty, remaining)
        if fifo:
            part = lay.remaining_value if take == lay.remaining_qty else money(
                lay.remaining_value / lay.remaining_qty * take)
            lay.remaining_value -= part
            value += part
        lay.remaining_qty -= take
        remaining -= take
        lay.save(update_fields=["remaining_qty", "remaining_value"])
    if not fifo:
        value = money(avg * min(qty, total_q))
        left_q, left_v = total_q - min(qty, total_q), total_v - value
        rest = [lay for lay in layers if lay.remaining_qty > 0]
        for i, lay in enumerate(rest):
            lay.remaining_value = left_v if i == len(rest) - 1 else money(
                left_v * lay.remaining_qty / left_q)
            left_v -= lay.remaining_value
            left_q -= lay.remaining_qty
            lay.save(update_fields=["remaining_value"])
    if remaining > 0:  # stock without a recorded cost (e.g. an opening balance)
        value += money(avg * remaining)
    return value


def stock_value(company, product=None, at=None):
    qs = ValuationLayer.objects.filter(company=company)
    if product is not None:
        qs = qs.filter(product=product)
    if at is not None:
        qs = qs.filter(date__lte=at)
    return qs.aggregate(t=Sum("value"))["t"] or ZERO


@transaction.atomic
def post_landed_cost(user, lc):
    """Split a landed cost over the receipt moves and add it to their value.
    The part still in stock raises the remaining stock value; the part
    already sold goes to cost of goods sold."""
    lc = LandedCost.objects.select_for_update().get(pk=lc.pk)
    if lc.state != LandedCost.DRAFT:
        raise ValidationError("Only draft landed costs can be posted.")
    total = lc.total
    if total <= 0:
        raise ValidationError("Add at least one cost line.")
    moves = list(StockMove.objects.filter(picking__in=lc.pickings.all(), state=StockMove.DONE,
                                          layers__quantity__gt=0).distinct())
    if not moves:
        raise ValidationError("Select at least one validated receipt.")
    layers = {m.pk: m.layers.filter(quantity__gt=0, parent=None).first() for m in moves}

    def basis(m):
        if lc.split_method == LandedCost.QUANTITY:
            return m.quantity
        if lc.split_method == LandedCost.VALUE:
            return layers[m.pk].value
        return Decimal(1)

    total_basis = sum((basis(m) for m in moves), ZERO)
    if total_basis <= 0:
        raise ValidationError("The selected receipts have no quantity or value to split on.")
    allocated = ZERO
    for i, m in enumerate(moves):
        share = total - allocated if i == len(moves) - 1 else money(total * basis(m) / total_basis)
        allocated += share
        lay = ValuationLayer.objects.select_for_update().get(pk=layers[m.pk].pk)
        in_stock = money(share * lay.remaining_qty / lay.quantity) if lay.quantity else ZERO
        sold = share - in_stock
        lay.remaining_value += in_stock
        lay.save(update_fields=["remaining_value"])
        adj = ValuationLayer.objects.create(
            company=lc.company, product=m.product, move=m, lot=lay.lot, quantity=0,
            value=share, remaining_qty=0, remaining_value=0, parent=lay, landed_cost=lc,
            description=f"{lc.name}: {m.reference}")
        if sold:
            # The share of goods already delivered goes to cost of sales, not stock.
            ValuationLayer.objects.create(
                company=lc.company, product=m.product, move=m, lot=lay.lot, quantity=0,
                value=-sold, remaining_qty=0, remaining_value=0, parent=lay, landed_cost=lc,
                description=f"{lc.name}: {m.reference} (already delivered)")
        LandedCostAllocation.objects.create(landed_cost=lc, move=m, amount=share,
                                            in_stock_amount=in_stock, sold_amount=sold)
        stock_valued.send(sender=ValuationLayer, layer=adj, move=m, kind="landed_cost",
                          in_stock=in_stock, sold=sold, landed_cost=lc)
        if cost_method(m.product) == ProductCategory.AVERAGE:
            m.product.standard_cost = average_cost(lc.company, m.product).quantize(
                Decimal("0.0001"))
            m.product.save(update_fields=["standard_cost"])
    lc.state, lc.posted_at = LandedCost.POSTED, timezone.now()
    lc.save(update_fields=["state", "posted_at"])
    audit(user, "post", f"Posted landed cost {lc} ({total:,.2f})", lc.name, company=lc.company)
    return lc


# ---------------------------------------------------------------------------
# QA inspection and quarantine release (Theis FR-07 to FR-10)
# ---------------------------------------------------------------------------
def _create_quality_checks(picking):
    kind = QualityCheck.RETURN if picking.kind == Picking.RETURN_IN else QualityCheck.RECEIPT
    created = 0
    for line in MoveLine.objects.filter(move__picking=picking, done=True).select_related(
            "lot", "product", "location_dest"):
        if not line.location_dest.is_quarantine:
            continue
        low = False
        days = min_receipt_days(line.product, picking.company)
        if kind == QualityCheck.RECEIPT and days and line.lot and line.lot.expiry_date:
            low = (line.lot.expiry_date - timezone.localdate()).days < days
        QualityCheck.objects.create(company=picking.company, kind=kind, picking=picking,
                                    product=line.product, lot=line.lot,
                                    location=line.location_dest, quantity=line.quantity,
                                    low_shelf_life=low)
        if low:
            ExpiryAlert.objects.create(company=picking.company, lot=line.lot,
                                       kind=ExpiryAlert.LOW_SHELF_RECEIPT,
                                       days_to_expiry=line.lot.days_to_expiry,
                                       quantity=line.quantity)
        created += 1
    if created:
        notify_roles("qa", f"{created} lot(s) from {picking} wait in quarantine for "
                           f"inspection.", "/inventory/quality/", company=picking.company)


@transaction.atomic
def inspect(user, qc, *, approved, rejected, reason=None, disposition="", storage_ok=True,
            documents_ok=True, notes=""):
    """Record the QA decision and act on it: release the approved quantity
    to sellable storage; scrap, return or keep the rejected quantity."""
    qc = QualityCheck.objects.select_for_update().get(pk=qc.pk)
    if qc.state != QualityCheck.PENDING:
        raise ValidationError("This lot has already been inspected.")
    approved, rejected = D(approved), D(rejected)
    if approved < 0 or rejected < 0 or approved + rejected != qc.quantity:
        raise ValidationError(f"Approved plus rejected quantity must equal the quantity in "
                              f"quarantine ({qc.quantity:g}).")
    if rejected and (reason is None or not disposition):
        raise ValidationError("Give a reason and a disposition for the rejected quantity.")
    if approved and not storage_ok and qc.product.is_cold_chain:
        raise ValidationError("A cold-chain lot that arrived out of temperature cannot be "
                              "released.")
    qc.approved_qty, qc.rejected_qty, qc.reason, qc.disposition = (approved, rejected, reason,
                                                                   disposition)
    qc.storage_ok, qc.documents_ok, qc.notes = storage_ok, documents_ok, notes
    qc.inspected_by, qc.inspected_at = user, timezone.now()
    qc.state = (QualityCheck.PASSED if not rejected else
                QualityCheck.FAILED if not approved else QualityCheck.PARTIAL)
    qc.save()
    wh = qc.location.warehouse
    if approved:
        move_stock(user, qc.company, qc.product, approved, qc.location,
                   wh.putaway_for(qc.product), lot=qc.lot, reference=f"QC-{qc.pk:05d} release")
    if rejected:
        if disposition == QualityCheck.SCRAP:
            request_scrap(user, qc.company, qc.product, rejected, qc.location, lot=qc.lot,
                          reason=_reason("write-off", "failed-qa", "Failed quality inspection"),
                          notes=f"Rejected at QA: {reason}. {notes}".strip(), quality_check=qc)
        elif disposition == QualityCheck.RETURN_VENDOR:
            vendor = qc.picking.partner if qc.picking else qc.lot.vendor
            origin_move = StockMove.objects.filter(
                picking=qc.picking, product=qc.product, lines__lot=qc.lot).first() \
                if qc.picking else None
            create_picking(qc.company, Picking.RETURN_OUT, wh,
                           [{"product": qc.product, "quantity": rejected, "lot": qc.lot,
                             "location_src": qc.location, "origin_move": origin_move}],
                           user=user, partner=vendor, origin=f"QC-{qc.pk:05d}",
                           location_src=qc.location, return_of=qc.picking)
        if not approved:
            qc.lot.hold, qc.lot.hold_reason = Lot.BLOCKED, f"Rejected at QA: {reason}"
            qc.lot.save(update_fields=["hold", "hold_reason"])
    audit(user, "approve", f"QA inspection of {qc.product.name} lot {qc.lot}: "
                           f"{approved:g} released, {rejected:g} rejected",
          f"QC-{qc.pk}", company=qc.company)
    if approved and qc.kind == QualityCheck.RECEIPT:
        notify_roles(["inventory", "warehouse"], f"{qc.product.name} lot {qc.lot} released by "
                                                 f"QA ({approved:g}).", qc.lot.get_absolute_url(),
                     company=qc.company, email=False)
    return qc


def _reason(kind, code, label):
    return ReasonCode.objects.get_or_create(kind=kind, code=code, defaults={"label": label})[0]


# ---------------------------------------------------------------------------
# Cycle counts (Theis module 2, FR-18 to FR-23)
# ---------------------------------------------------------------------------
def _count_quants(count, lot_ids=None):
    qs = Quant.objects.filter(company=count.company, location__usage=Location.INTERNAL,
                              location__warehouse=count.warehouse, quantity__gt=0)
    if count.scope == StockCount.SCOPE_LOCATION and count.location_id:
        qs = qs.filter(location_id__in=locations_within(count.location))
    elif count.scope == StockCount.SCOPE_CATEGORY and count.category_id:
        qs = qs.filter(Q(product__category=count.category) |
                       Q(product__category__parent=count.category))
    elif count.scope == StockCount.SCOPE_LOTS:
        qs = qs.filter(lot_id__in=lot_ids or [])
    return qs.select_related("product", "lot", "location")


@transaction.atomic
def schedule_count(user, company, *, warehouse, assigned_to, count_type=StockCount.CYCLE,
                   scope=StockCount.SCOPE_WAREHOUSE, scheduled_date=None, location=None,
                   category=None, lot_ids=None):
    """UC-10: schedule a count; it starts (and freezes the stock) on its date."""
    scheduled_date = scheduled_date or timezone.localdate()
    count = StockCount(company=company, name=Sequence.next(company, "count", prefix="CNT/{year}/"),
                       count_type=count_type, warehouse=warehouse, scope=scope,
                       location=location, category=category, scheduled_date=scheduled_date,
                       assigned_to=assigned_to, created_by=user)
    quants = list(_count_quants(count, lot_ids))
    if not quants:
        raise ValidationError("There is no stock in the selected scope.")
    busy = [q for q in quants if q.counting_id]
    if busy:
        raise ValidationError(f"Another count ({busy[0].counting}) already covers some of this "
                              f"stock.")
    count.save()
    for q in quants:
        StockCountLine.objects.create(count=count, product=q.product, lot=q.lot,
                                      location=q.location, system_qty=q.quantity)
    notify(assigned_to, f"Stock count {count} is assigned to you for "
                        f"{scheduled_date:%d %b %Y}.", count.get_absolute_url())
    audit(user, "create", f"Scheduled count {count}", count.name, company=company)
    if scheduled_date <= timezone.localdate():
        start_count(count)
    return count


@transaction.atomic
def start_count(count):
    """FR-19: freeze movements of the counted stock and snapshot quantities."""
    if count.state != StockCount.SCHEDULED:
        return count
    for line in count.lines.all():
        q = Quant.objects.filter(product=line.product, lot=line.lot,
                                 location=line.location).first()
        if q:
            if q.counting_id and q.counting_id != count.pk:
                raise ValidationError(f"{line.product.name} lot {line.lot} is already being "
                                      f"counted in {q.counting}.")
            q.counting = count
            q.save(update_fields=["counting"])
        line.system_qty = q.quantity if q else ZERO
        line.save(update_fields=["system_qty"])
    count.state = StockCount.IN_PROGRESS
    count.save(update_fields=["state"])
    return count


def _unit_cost(company, product):
    return average_cost(company, product)


def _variance(line):
    counted = ZERO if line.not_found else D(line.counted_qty)
    line.variance_qty = counted - line.system_qty
    line.variance_value = money(_unit_cost(line.count.company, line.product) * line.variance_qty)
    tol = rule("count_tolerance_pct", line.count.company) / 100
    if line.system_qty == 0:
        return line.variance_qty != 0
    return abs(line.variance_qty) > tol * line.system_qty


@transaction.atomic
def submit_count(user, count, entries, extras=()):
    """UC-11 / FR-20, FR-21. ``entries``: line id → {"counted": Decimal or
    None, "not_found": bool}. ``extras``: stock found that was not on the
    sheet: dicts with product, location, lot_name, expiry_date, quantity.
    Lines within tolerance post at once; flagged lines go to reconciliation."""
    if count.state != StockCount.IN_PROGRESS:
        raise ValidationError("This count is not open for counting.")
    open_states = [StockCountLine.PENDING, StockCountLine.RECOUNT]
    lines = list(count.lines.filter(state__in=open_states).select_related("product", "lot"))
    for line in lines:
        e = entries.get(line.pk, {})
        if e.get("counted") in (None, "") and not e.get("not_found"):
            raise ValidationError("Enter a quantity for every line or mark it as not found.")
    for ex in extras:
        product = ex["product"]
        if product.tracking != product.NONE and not ex.get("lot_name"):
            raise ValidationError(f"Enter the lot number of the extra {product.name} found.")
        if product.use_expiry and not ex.get("expiry_date"):
            raise ValidationError(f"Enter the expiry date of the extra {product.name} found.")
        StockCountLine.objects.create(count=count, product=product, location=ex["location"],
                                      system_qty=0, counted_qty=D(ex["quantity"]),
                                      is_extra=True, extra_lot_name=ex.get("lot_name", ""),
                                      extra_expiry=ex.get("expiry_date"))
    for line in count.lines.filter(state__in=open_states).select_related("product", "lot"):
        if not line.is_extra:
            e = entries.get(line.pk, {})
            line.not_found = bool(e.get("not_found"))
            line.counted_qty = None if line.not_found else D(e.get("counted"))
        flagged = _variance(line)
        line.state = StockCountLine.FLAGGED if flagged else StockCountLine.WITHIN
        line.save()
        if not flagged and line.variance_qty:
            _post_adjustment(line, user, "within tolerance")
    count.state, count.submitted_at = StockCount.SUBMITTED, timezone.now()
    count.save(update_fields=["state", "submitted_at"])
    flagged = count.lines.filter(state=StockCountLine.FLAGGED).count()
    audit(user, "submit", f"Submitted count {count} ({flagged} flagged)", count.name,
          company=count.company)
    if flagged:
        notify_roles("inventory", f"Count {count} submitted with {flagged} flagged "
                                  f"variance(s) to reconcile.", count.get_absolute_url(),
                     company=count.company)
    else:
        close_count(count)
    return count


def _post_adjustment(line, user, note=""):
    count, company = line.count, line.count.company
    loss = virtual_location(company, Location.LOSS)
    if line.is_extra:
        lot = None
        if line.product.tracking != line.product.NONE:
            lot = get_or_create_lot(company, line.product, line.extra_lot_name,
                                    expiry_date=line.extra_expiry, check_dates=False)
        line.lot = lot
    qty = line.variance_qty
    # The count itself froze this stock: lift the freeze for its own adjustment.
    frozen = Quant.objects.filter(product=line.product, lot=line.lot, location=line.location,
                                  counting=count)
    ids = list(frozen.values_list("pk", flat=True))
    frozen.update(counting=None)
    move = None
    if qty > 0:
        move = move_stock(user, company, line.product, qty, loss, line.location, lot=line.lot,
                          reference=f"{count} adjustment",
                          price_unit=_unit_cost(company, line.product))
    elif qty < 0:
        move = move_stock(user, company, line.product, -qty, line.location, loss,
                          lot=line.lot, reference=f"{count} adjustment")
    if count.state != StockCount.CLOSED:
        Quant.objects.filter(pk__in=ids).update(counting=count)
    line.move = move
    if line.state != StockCountLine.WITHIN:
        line.state = StockCountLine.POSTED
    line.save()
    count.adjustment_value = money(count.adjustment_value + abs(line.variance_value))
    count.save(update_fields=["adjustment_value"])
    audit(user, "adjust", f"Count adjustment {count}: {line.product.name} lot {line.lot} "
                          f"{line.system_qty:g} → {line.system_qty + line.variance_qty:g} {note}",
          count.name, old=line.system_qty, new=line.system_qty + line.variance_qty,
          company=company)


@transaction.atomic
def reconcile_count(user, count, decisions):
    """UC-12 / FR-22, FR-23. ``decisions``: flagged line id → {"action":
    "recount"} or {"action": "post", "reason": ReasonCode}. Adjustments at or
    above the approval value wait for the General Manager."""
    if count.state != StockCount.SUBMITTED:
        raise ValidationError("Only submitted counts can be reconciled.")
    threshold = rule("count_approval_value", count.company)
    recounts = 0
    for line in count.lines.filter(state=StockCountLine.FLAGGED).select_related("product"):
        d = decisions.get(line.pk)
        if not d:
            raise ValidationError("Give a reason or ask for a recount on every flagged line.")
        if d["action"] == "recount":
            line.state, line.counted_qty, line.not_found = StockCountLine.RECOUNT, None, False
            line.recount_round += 1
            line.save()
            recounts += 1
            continue
        if not d.get("reason"):
            raise ValidationError("Select a reason code for every flagged variance.")
        line.reason = d["reason"]
        if abs(line.variance_value) >= threshold:
            line.state = StockCountLine.AWAITING
            line.save()
            notify_roles("gm", f"Stock adjustment of {abs(line.variance_value):,.2f} "
                               f"{count.company.currency} on {count} waits for your approval.",
                         "/inventory/approvals/", level="warning", company=count.company)
        else:
            line.save()
            _post_adjustment(line, user, d["reason"].label)
    if recounts:
        count.state = StockCount.IN_PROGRESS
        count.save(update_fields=["state"])
        notify(count.assigned_to, f"Blind recount requested on {count} ({recounts} line(s)).",
               count.get_absolute_url())
    else:
        _maybe_close(count)
    return count


@transaction.atomic
def decide_adjustment(user, line, approve, comment=""):
    """UC-13: the General Manager approves or rejects an adjustment; a
    rejection sends the line back for a recount."""
    if line.state != StockCountLine.AWAITING:
        raise ValidationError("This adjustment is not waiting for approval.")
    if not approve and not comment:
        raise ValidationError("Give a comment when rejecting an adjustment.")
    count = line.count
    line.approved_by, line.decision_comment, line.decided_at = user, comment, timezone.now()
    if approve:
        line.save()
        _post_adjustment(line, user, f"approved: {comment}")
        audit(user, "approve", f"Approved adjustment on {count}", count.name, new=comment,
              company=count.company)
        _maybe_close(count)
    else:
        line.state, line.counted_qty = StockCountLine.RECOUNT, None
        line.recount_round += 1
        line.save()
        count.state = StockCount.IN_PROGRESS
        count.save(update_fields=["state"])
        audit(user, "reject", f"Rejected adjustment on {count}", count.name, new=comment,
              company=count.company)
        notify(count.assigned_to, f"Recount requested on {count}: {comment}",
               count.get_absolute_url())
    return line


def _maybe_close(count):
    open_states = [StockCountLine.PENDING, StockCountLine.FLAGGED, StockCountLine.AWAITING,
                   StockCountLine.RECOUNT]
    if not count.lines.filter(state__in=open_states).exists():
        close_count(count)


def close_count(count):
    """Close the count, lift the freeze and record accuracy (UC-12)."""
    lines = list(count.lines.all())
    right = sum(1 for ln in lines if ln.state == StockCountLine.WITHIN and ln.variance_qty == 0
                and ln.recount_round == 0)
    count.accuracy = money(Decimal(right * 100) / len(lines)) if lines else None
    count.state, count.closed_at = StockCount.CLOSED, timezone.now()
    count.save(update_fields=["accuracy", "state", "closed_at"])
    Quant.objects.filter(counting=count).update(counting=None)
    return count


@transaction.atomic
def cancel_count(user, count):
    if count.state == StockCount.CLOSED:
        raise ValidationError("A closed count cannot be cancelled.")
    Quant.objects.filter(counting=count).update(counting=None)
    count.state = StockCount.CANCELLED
    count.save(update_fields=["state"])
    audit(user, "cancel", f"Cancelled count {count}", count.name, company=count.company)


# ---------------------------------------------------------------------------
# Scrap and write-off with dual approval (Theis module 4, FR-36 to FR-39)
# ---------------------------------------------------------------------------
@transaction.atomic
def request_scrap(user, company, product, quantity, location, *, reason, lot=None,
                  disposal_method=Scrap.DESTRUCTION, notes="", quality_check=None, recall=None):
    """Request a write-off. The quantity is blocked (reserved) at once so it
    cannot be sold while the request waits for approval."""
    quantity = D(quantity)
    if quantity <= 0:
        raise ValidationError("The quantity must be greater than zero.")
    if product.tracking != product.NONE and lot is None:
        raise ValidationError("Select the lot to write off.")
    q = Quant.objects.select_for_update().filter(product=product, lot=lot,
                                                 location=location).first()
    if q is None or q.available < quantity:
        raise ValidationError(f"Only {q.available if q else 0:g} of lot {lot} is free in "
                              f"{location}.")
    q.reserved += quantity
    q.save(update_fields=["reserved"])
    scrap = Scrap.objects.create(
        company=company, name=Sequence.next(company, "scrap", prefix="WO/{year}/"),
        product=product, lot=lot, location=location, quantity=quantity, reason=reason,
        disposal_method=disposal_method, notes=notes, requested_by=user,
        estimated_value=money(average_cost(company, product) * quantity),
        quality_check=quality_check, recall=recall)
    audit(user, "create", f"Requested write-off {scrap}: {quantity:g} {product.name} lot {lot}",
          scrap.name, company=company)
    notify_roles(["gm", "qa"], f"Write-off {scrap} ({product.name} lot {lot}, "
                               f"{scrap.estimated_value:,.2f} {company.currency}) needs your "
                               f"approval.", scrap.get_absolute_url(), level="warning",
                 company=company)
    if scrap.estimated_value >= rule("scrap_value_notify_management", company):
        notify_roles("management", f"Large write-off requested: {scrap} "
                                   f"({scrap.estimated_value:,.2f} {company.currency}).",
                     scrap.get_absolute_url(), level="warning", company=company)
    return scrap


def _release_block(scrap):
    Quant.objects.filter(product=scrap.product, lot=scrap.lot, location=scrap.location).update(
        reserved=F("reserved") - scrap.quantity)


@transaction.atomic
def approve_scrap(user, scrap):
    """FR-38: General Manager and QA approve, in either order, and they must
    be two different people. The second approval posts the write-off."""
    scrap = Scrap.objects.select_for_update().get(pk=scrap.pk)
    if scrap.state != Scrap.PENDING:
        raise ValidationError("This write-off is not waiting for approval.")
    now = timezone.now()
    if user.has_role("gm") and scrap.gm_approved_by_id is None \
            and scrap.qa_approved_by_id != user.pk:
        scrap.gm_approved_by, scrap.gm_approved_at = user, now
        side = "General Manager"
    elif user.has_role("qa") and scrap.qa_approved_by_id is None \
            and scrap.gm_approved_by_id != user.pk:
        scrap.qa_approved_by, scrap.qa_approved_at = user, now
        side = "QA"
    else:
        raise ValidationError("The second approval must come from a different person with "
                              "the other role (General Manager or QA).")
    scrap.save()
    audit(user, "approve", f"{side} approved write-off {scrap}", scrap.name,
          company=scrap.company)
    if scrap.gm_approved_by_id and scrap.qa_approved_by_id:
        _post_scrap(user, scrap)
    return scrap


def _post_scrap(user, scrap):
    _release_block(scrap)
    dest = virtual_location(scrap.company, Location.SCRAP)
    move = move_stock(user, scrap.company, scrap.product, scrap.quantity, scrap.location, dest,
                      lot=scrap.lot, reference=f"{scrap} write-off")
    layer = move.layers.first()
    scrap.move, scrap.value = move, -layer.value if layer else ZERO
    scrap.state = Scrap.APPROVED
    scrap.save(update_fields=["move", "value", "state"])
    audit(user, "stock", f"Posted write-off {scrap} ({scrap.value:,.2f})", scrap.name,
          company=scrap.company)
    notify(scrap.requested_by, f"Write-off {scrap} approved and posted. Record the disposal "
                               f"when it is done.", scrap.get_absolute_url())


@transaction.atomic
def reject_scrap(user, scrap, comment):
    """Theis decision 7: a rejected write-off keeps its stock blocked until it
    is resubmitted or cancelled."""
    if scrap.state != Scrap.PENDING:
        raise ValidationError("This write-off is not waiting for approval.")
    if not user.has_role("gm", "qa"):
        raise ValidationError("Only the General Manager or QA can reject a write-off.")
    if not comment:
        raise ValidationError("Give a reason for the rejection.")
    scrap.state, scrap.rejection_comment = Scrap.REJECTED, comment
    scrap.save(update_fields=["state", "rejection_comment"])
    audit(user, "reject", f"Rejected write-off {scrap}", scrap.name, new=comment,
          company=scrap.company)
    notify(scrap.requested_by, f"Write-off {scrap} rejected: {comment}",
           scrap.get_absolute_url(), level="warning")
    return scrap


@transaction.atomic
def resubmit_scrap(user, scrap):
    if scrap.state != Scrap.REJECTED:
        raise ValidationError("Only rejected write-offs can be resubmitted.")
    scrap.state = Scrap.PENDING
    scrap.gm_approved_by = scrap.qa_approved_by = None
    scrap.gm_approved_at = scrap.qa_approved_at = None
    scrap.save()
    audit(user, "submit", f"Resubmitted write-off {scrap}", scrap.name, company=scrap.company)
    return scrap


@transaction.atomic
def cancel_scrap(user, scrap):
    if scrap.state not in (Scrap.PENDING, Scrap.REJECTED):
        raise ValidationError("Only pending or rejected write-offs can be cancelled.")
    _release_block(scrap)
    scrap.state = Scrap.CANCELLED
    scrap.save(update_fields=["state"])
    audit(user, "cancel", f"Cancelled write-off {scrap}", scrap.name, company=scrap.company)
    return scrap


@transaction.atomic
def record_disposal(user, scrap, disposal_date, disposal_cost, certificate_ref):
    """FR-39: disposal date, cost and certificate after the write-off."""
    if scrap.state != Scrap.APPROVED:
        raise ValidationError("Record the disposal after the write-off is approved.")
    if not certificate_ref:
        raise ValidationError("Enter the disposal certificate reference.")
    if disposal_date > timezone.localdate():
        raise ValidationError("The disposal date cannot be in the future.")
    scrap.disposal_date, scrap.disposal_cost = disposal_date, D(disposal_cost)
    scrap.certificate_ref, scrap.state = certificate_ref, Scrap.DISPOSED
    scrap.save()
    audit(user, "update", f"Recorded disposal of {scrap}", scrap.name,
          new=f"{certificate_ref} cost {disposal_cost}", company=scrap.company)
    return scrap


# ---------------------------------------------------------------------------
# Expiry monitoring (Theis module 3) and the internal near-expiry route
# ---------------------------------------------------------------------------
def lots_in_stock(company):
    return Lot.objects.filter(company=company, stock__quantity__gt=0,
                              stock__location__usage=Location.INTERNAL).distinct()


def _alert_once(lot, kind, days, qty):
    if ExpiryAlert.objects.filter(lot=lot, kind=kind, state=ExpiryAlert.OPEN).exists():
        return False
    ExpiryAlert.objects.create(company=lot.company, lot=lot, kind=kind, days_to_expiry=days,
                               quantity=qty)
    return True


@transaction.atomic
def run_expiry_scan(company, today=None):
    """UC-14 / FR-24 to FR-26 and FR-37, for one company. Returns counts."""
    today = today or timezone.localdate()
    window = rule_int("near_expiry_days", company)
    esc_days = rule_int("near_expiry_escalation_days", company)
    out = {"scanned": 0, "near_expiry": 0, "below_min": 0, "expired": 0, "escalated": 0}
    for lot in lots_in_stock(company).filter(expiry_date__isnull=False).select_related(
            "product"):
        out["scanned"] += 1
        days = (lot.expiry_date - today).days
        qty = lot.qty_on_hand
        link = lot.get_absolute_url()
        if days < 0:
            if _alert_once(lot, ExpiryAlert.EXPIRED, days, qty):
                out["expired"] += 1
                notify_roles("inventory", f"Expired: {lot.product.name} lot {lot} ({qty:g} on "
                                          f"hand). Request a write-off.", link, level="danger",
                             company=company)
            continue
        if days < min_sale_days(lot.product, company):
            if _alert_once(lot, ExpiryAlert.BELOW_MIN, days, qty):
                out["below_min"] += 1
        if days <= window and lot.product.category.is_expiring and lot.near_expiry_since is None:
            lot.near_expiry_since, lot.last_action_at, lot.escalated = today, today, False
            lot.save(update_fields=["near_expiry_since", "last_action_at", "escalated"])
            _alert_once(lot, ExpiryAlert.NEAR_EXPIRY, days, qty)
            out["near_expiry"] += 1
            notify_roles(["inventory", "sales", "sales_manager"],
                         f"Near expiry: {lot.product.name} lot {lot}, {days} days left, "
                         f"{qty:g} on hand.", link, level="warning", company=company,
                         email=False)
        if lot.near_expiry_since and not lot.escalated and lot.last_action_at and \
                (today - lot.last_action_at).days >= esc_days:
            lot.escalated = True
            lot.save(update_fields=["escalated"])
            _alert_once(lot, ExpiryAlert.ESCALATION, days, qty)
            out["escalated"] += 1
            notify_roles("gm", f"No action for {esc_days} days on near-expiry {lot.product.name} "
                               f"lot {lot} ({days} days left).", link, level="danger",
                         company=company)
    # Alerts for lots that are now empty are closed.
    ExpiryAlert.objects.filter(company=company, state=ExpiryAlert.OPEN).exclude(
        lot__in=lots_in_stock(company)).update(state=ExpiryAlert.CLOSED)
    return out


def mark_actioned(lot):
    lot.last_action_at, lot.escalated = timezone.localdate(), False
    lot.save(update_fields=["last_action_at", "escalated"])
    lot.alerts.filter(state=ExpiryAlert.OPEN, kind__in=[
        ExpiryAlert.NEAR_EXPIRY, ExpiryAlert.ESCALATION]).update(state=ExpiryAlert.ACTIONED)


def delivered_qty(company, product, start, end=None):
    """Quantity delivered to customers less customer returns, by date."""
    qs = MoveLine.objects.filter(company=company, product=product, done=True, date__date__gte=start)
    if end:
        qs = qs.filter(date__date__lte=end)
    out = qs.filter(location_dest__usage=Location.CUSTOMER).aggregate(t=Sum("quantity"))["t"]
    back = qs.filter(location_src__usage=Location.CUSTOMER).aggregate(t=Sum("quantity"))["t"]
    return (out or ZERO) - (back or ZERO)


def avg_monthly_sales(company, product, months=12):
    """Theis FR-28: average monthly sales over the last months."""
    start = timezone.localdate() - timedelta(days=int(months * 30.4))
    return delivered_qty(company, product, start) / months


def projected_unsold(lot):
    """Theis FR-28: quantity of the lot projected to be left when it can no
    longer be sold, if sales continue at the average rate and earlier-expiring
    lots are sold first."""
    if lot.expiry_date is None:
        return ZERO
    company, product = lot.company, lot.product
    rate = avg_monthly_sales(company, product) / Decimal("30.4")
    days = max(0, lot.days_to_expiry - min_sale_days(product, company))
    earlier = sum((x.qty_sellable for x in Lot.objects.filter(
        company=company, product=product, expiry_date__lt=lot.expiry_date)), ZERO)
    capacity = max(ZERO, rate * days - earlier)
    return max(ZERO, lot.qty_on_hand - capacity).quantize(Decimal(1))


@transaction.atomic
def record_offer(user, lot, customer, quantity, outcome=NearExpiryOffer.PENDING, note="",
                 unit_price=None):
    """UC-15: offer of a near-expiry lot to an existing customer."""
    quantity = D(quantity)
    if quantity <= 0 or quantity > lot.qty_sellable:
        raise ValidationError(f"Offer between 1 and {lot.qty_sellable:g} (sellable stock).")
    blockers = lot.product.sale_blockers(customer, expiry_date=lot.expiry_date)
    if blockers:
        raise ValidationError(" ".join(blockers))
    offer = NearExpiryOffer.objects.create(company=lot.company, lot=lot, customer=customer,
                                           quantity=quantity, outcome=outcome, note=note,
                                           unit_price=unit_price, offered_by=user)
    mark_actioned(lot)
    audit(user, "create", f"Offered {quantity:g} of lot {lot} to {customer}", f"LOT-{lot.pk}",
          company=lot.company)
    return offer


def near_expiry_lots(company, product=None, customer=None):
    """Lots inside the near-expiry window that can still be sold, oldest
    expiry first. With ``customer``, only lots that pass
    ``product.sale_blockers(customer, expiry_date=lot.expiry_date)``.
    (Integration contract with the CRM: see docs/ARCHITECTURE.md.)"""
    today = timezone.localdate()
    window = today + timedelta(days=rule_int("near_expiry_days", company))
    qs = lots_in_stock(company).filter(expiry_date__isnull=False, expiry_date__gte=today,
                                       expiry_date__lte=window, hold=Lot.OK)
    if product is not None:
        qs = qs.filter(product=product)
    out = []
    for lot in qs.select_related("product", "product__category").order_by("expiry_date", "pk"):
        if lot.days_to_expiry < min_sale_days(lot.product, company) or lot.qty_sellable <= 0:
            continue
        if customer is not None and lot.product.sale_blockers(customer,
                                                               expiry_date=lot.expiry_date):
            continue
        out.append(lot)
    return out


# ---------------------------------------------------------------------------
# Traceability and recalls
# ---------------------------------------------------------------------------
def trace(lot):
    """Backward (where the lot came from) and forward (where it went)."""
    lines = list(MoveLine.objects.filter(lot=lot, done=True).select_related(
        "move__picking__partner", "location_src", "location_dest").order_by("date", "id"))
    receipts = [ln for ln in lines if ln.location_src.usage == Location.VENDOR]
    customers = defaultdict(lambda: {"delivered": ZERO, "returned": ZERO, "refs": []})
    for ln in lines:
        p = ln.move.picking
        partner = p.partner if p else None
        if ln.location_dest.usage == Location.CUSTOMER:
            c = customers[partner]
            c["delivered"] += ln.quantity
            c["refs"].append(p.name if p else ln.move.reference)
        elif ln.location_src.usage == Location.CUSTOMER:
            customers[partner]["returned"] += ln.quantity
    return {"lines": lines, "receipts": receipts,
            "checks": list(lot.quality_checks.all()),
            "customers": [(k, v) for k, v in customers.items()],
            "on_hand": list(lot.quants().select_related("location"))}


@transaction.atomic
def create_recall(user, company, product, lots, *, reason, source=Recall.MANUFACTURER,
                  authority_ref=""):
    """Block the lots at once and tell QA, inventory, sales and management."""
    if not lots:
        raise ValidationError("Select at least one lot.")
    if any(lt.product_id != product.pk for lt in lots):
        raise ValidationError("All lots must be of the recalled product.")
    recall = Recall.objects.create(company=company, product=product, reason=reason,
                                   source=source, authority_ref=authority_ref, created_by=user,
                                   name=Sequence.next(company, "recall", prefix="RCL/{year}/"))
    recall.lots.set(lots)
    for lot in lots:
        lot.hold, lot.hold_reason = Lot.RECALLED, f"{recall}: {reason}"[:255]
        lot.save(update_fields=["hold", "hold_reason"])
        # Pending deliveries must not ship recalled stock.
        for line in MoveLine.objects.filter(lot=lot, done=False,
                                            move__picking__kind=Picking.DELIVERY):
            move = line.move
            unreserve_move(move)
            reserve_move(move)
            _update_picking_state(move.picking)
    audit(user, "create", f"Recall {recall} of {product.name}: lots "
                          f"{', '.join(lt.name for lt in lots)}", recall.name, new=reason,
          company=company)
    notify_roles(["qa", "inventory", "warehouse", "sales_manager", "gm", "regulatory"],
                 f"Recall {recall}: {product.name} lots {', '.join(lt.name for lt in lots)} are "
                 f"blocked.", recall.get_absolute_url(), level="danger", company=company)
    return recall


@transaction.atomic
def quarantine_recalled_stock(user, recall):
    """Move recalled stock on hand into quarantine, one transfer per warehouse."""
    by_wh = defaultdict(list)
    for lot in recall.lots.all():
        for q in lot.quants().filter(location__is_quarantine=False).select_related(
                "location__warehouse"):
            if q.available > 0:
                by_wh[q.location.warehouse].append(q)
    pickings = []
    for wh, quants in by_wh.items():
        lines = [{"product": q.product, "quantity": q.available, "lot": q.lot,
                  "location_src": q.location,
                  "location_dest": wh.quarantine_for(q.product)} for q in quants]
        p = create_picking(recall.company, Picking.INTERNAL, wh, lines, user=user,
                           origin=recall.name, recall=recall,
                           location_src=wh.view_location,
                           location_dest=wh.quarantine_location)
        validate_picking(user, p)
        pickings.append(p)
    if not pickings:
        raise ValidationError("No recalled stock outside quarantine.")
    return pickings


@transaction.atomic
def close_recall(user, recall, note):
    if not note:
        raise ValidationError("Write a closing note (what happened to the stock).")
    recall.state, recall.closed_at, recall.closing_note = Recall.CLOSED, timezone.now(), note
    recall.save()
    audit(user, "close", f"Closed recall {recall}", recall.name, new=note,
          company=recall.company)
    return recall


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------
AGE_BANDS = [(0, 90, "0–90 days"), (91, 180, "91–180 days"), (181, 365, "181–365 days"),
             (366, None, "Over 1 year")]


def stock_ageing(company, warehouse=None):
    """Quantity and value of stock on hand by age band (days since arrival)."""
    today = timezone.localdate()
    qs = Quant.objects.filter(company=company, quantity__gt=0,
                              location__usage=Location.INTERNAL).select_related("product")
    if warehouse:
        qs = qs.filter(location__warehouse=warehouse)
    costs = {}
    rows = defaultdict(lambda: [ZERO] * (len(AGE_BANDS) * 2))
    for q in qs:
        age = (today - timezone.localdate(q.in_date)).days
        idx = next(i for i, (lo, hi, _) in enumerate(AGE_BANDS) if hi is None or age <= hi)
        if q.product_id not in costs:
            costs[q.product_id] = average_cost(company, q.product)
        r = rows[q.product]
        r[idx * 2] += q.quantity
        r[idx * 2 + 1] += money(q.quantity * costs[q.product_id])
    return sorted(rows.items(), key=lambda kv: kv[0].name)
