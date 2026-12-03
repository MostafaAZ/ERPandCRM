"""Inventory: warehouses and locations (with cold-chain and quarantine
locations), lots with expiry dates, stock per lot and location, transfers
(receipts, deliveries, internal moves and returns), QA inspection, cycle
counts, scrap and write-off, expiry monitoring, recalls, stock valuation and
landed costs.

Every stock change is a validated ``MoveLine`` between two locations, so the
moves history is complete and lots can be traced forwards and backwards.
Business logic lives in ``inventory.services``.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from core.models import Company, CompanyOwned, Country, ReasonCode, Region
from products.models import StorageCondition

User = settings.AUTH_USER_MODEL
ZERO = Decimal(0)
QTY = dict(max_digits=16, decimal_places=4, default=0)
MONEY = dict(max_digits=18, decimal_places=4, default=0)


# ---------------------------------------------------------------------------
# Warehouses and locations
# ---------------------------------------------------------------------------
class Warehouse(CompanyOwned):
    name = models.CharField(max_length=80)
    code = models.CharField(max_length=8, help_text="Short code used in references, e.g. CAI")
    address = models.CharField(max_length=255, blank=True)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL)
    is_active = models.BooleanField(default=True)
    # Set when the standard locations are created.
    view_location = models.ForeignKey("Location", null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="+")
    stock_location = models.ForeignKey("Location", null=True, blank=True,
                                       on_delete=models.PROTECT, related_name="+",
                                       help_text="Default sellable (ambient) stock")
    cold_location = models.ForeignKey("Location", null=True, blank=True,
                                      on_delete=models.PROTECT, related_name="+",
                                      help_text="Default putaway for refrigerated products")
    frozen_location = models.ForeignKey("Location", null=True, blank=True,
                                        on_delete=models.PROTECT, related_name="+",
                                        help_text="Default putaway for frozen products")
    quarantine_location = models.ForeignKey("Location", null=True, blank=True,
                                            on_delete=models.PROTECT, related_name="+",
                                            help_text="Receipts wait here for QA release")
    cold_quarantine_location = models.ForeignKey(
        "Location", null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        help_text="Refrigerated quarantine for cold-chain receipts and returns")

    class Meta:
        ordering = ["name"]
        unique_together = [("company", "code")]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:warehouse", args=[self.pk])

    def putaway_for(self, product):
        """Default sellable location for a product, by its storage condition."""
        if product.storage == StorageCondition.FROZEN and self.frozen_location_id:
            return self.frozen_location
        if product.storage in (StorageCondition.REFRIGERATED, StorageCondition.FROZEN) \
                and self.cold_location_id:
            return self.cold_location
        return self.stock_location

    def quarantine_for(self, product):
        """Where receipts and returns of a product wait for QA."""
        if product.is_cold_chain and self.cold_quarantine_location_id:
            return self.cold_quarantine_location
        return self.quarantine_location


class Location(CompanyOwned):
    VIEW, INTERNAL, VENDOR, CUSTOMER, LOSS, SCRAP, TRANSIT = (
        "view", "internal", "vendor", "customer", "inventory", "scrap", "transit")
    USAGES = [(VIEW, "View (grouping only)"), (INTERNAL, "Internal storage"),
              (VENDOR, "Vendors"), (CUSTOMER, "Customers"),
              (LOSS, "Inventory loss / gain"), (SCRAP, "Scrap"), (TRANSIT, "Transit")]

    name = models.CharField(max_length=80)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                               related_name="children")
    warehouse = models.ForeignKey(Warehouse, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="locations")
    usage = models.CharField(max_length=10, choices=USAGES, default=INTERNAL)
    storage = models.CharField(max_length=12, choices=StorageCondition.choices,
                               default=StorageCondition.AMBIENT,
                               help_text="Storage condition this location provides")
    is_quarantine = models.BooleanField(
        default=False, help_text="Stock here is held for QA and can never be reserved or sold")
    capacity = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True,
                                   help_text="Maximum units (optional)")
    barcode = models.CharField(max_length=40, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["warehouse__name", "name"]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self):
        if self.warehouse_id and self.usage != self.VIEW:
            return f"{self.warehouse.code}/{self.name}"
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:location", args=[self.pk])

    @property
    def is_internal(self):
        return self.usage == self.INTERNAL

    @property
    def is_cold_chain(self):
        return self.storage in (StorageCondition.REFRIGERATED, StorageCondition.FROZEN)

    @property
    def sellable(self):
        return self.usage == self.INTERNAL and not self.is_quarantine


# ---------------------------------------------------------------------------
# Lots and stock
# ---------------------------------------------------------------------------
class Lot(CompanyOwned):
    """A lot (batch): one product sharing one lot number and expiry date.
    Stock is held per lot and never merged."""

    OK, BLOCKED, RECALLED = "ok", "blocked", "recalled"
    HOLDS = [(OK, "Available"), (BLOCKED, "Blocked"), (RECALLED, "Recalled")]

    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="lots")
    name = models.CharField("Lot number", max_length=60)
    manufacture_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True, db_index=True)
    hold = models.CharField(max_length=10, choices=HOLDS, default=OK,
                            help_text="Blocked and recalled lots cannot be reserved or sold")
    hold_reason = models.CharField(max_length=255, blank=True)
    vendor = models.ForeignKey("contacts.Partner", null=True, blank=True,
                               on_delete=models.SET_NULL, related_name="+")
    country_of_origin = models.ForeignKey(Country, null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name="+")
    vendor_lot = models.CharField("Manufacturer's lot", max_length=60, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    # Expiry monitoring (Theis FR-24 to FR-26)
    near_expiry_since = models.DateField(null=True, blank=True)
    last_action_at = models.DateField(null=True, blank=True)
    escalated = models.BooleanField(default=False)

    class Meta:
        ordering = ["expiry_date", "name"]
        unique_together = [("product", "name")]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:lot", args=[self.pk])

    @property
    def days_to_expiry(self):
        if self.expiry_date is None:
            return None
        return (self.expiry_date - timezone.localdate()).days

    @property
    def is_expired(self):
        return self.expiry_date is not None and self.expiry_date < timezone.localdate()

    @property
    def lot_number(self):
        return self.name

    @property
    def quantity_available(self):
        """Sellable quantity (the CRM contract name)."""
        return self.qty_sellable

    def quants(self):
        return self.stock.filter(quantity__gt=0, location__usage=Location.INTERNAL)

    @property
    def qty_on_hand(self):
        return self.quants().aggregate(t=Sum("quantity"))["t"] or ZERO

    @property
    def qty_sellable(self):
        """On hand in sellable (non-quarantine) locations, less reservations."""
        agg = self.quants().filter(location__is_quarantine=False).aggregate(
            q=Sum("quantity"), r=Sum("reserved"))
        return max(ZERO, (agg["q"] or ZERO) - (agg["r"] or ZERO))

    def shelf_life_pct(self, on=None):
        """Remaining shelf life as a % of the total (manufacture to expiry)."""
        if not (self.expiry_date and self.manufacture_date):
            return None
        total = (self.expiry_date - self.manufacture_date).days
        left = (self.expiry_date - (on or timezone.localdate())).days
        return None if total <= 0 else round(Decimal(left * 100) / total, 1)


class Quant(models.Model):
    """Quantity of one product (and lot) in one location."""

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT,
                                related_name="quants")
    lot = models.ForeignKey(Lot, null=True, blank=True, on_delete=models.PROTECT,
                            related_name="stock")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="quants")
    quantity = models.DecimalField(**QTY)
    reserved = models.DecimalField(**QTY)
    in_date = models.DateTimeField(default=timezone.now, help_text="First arrival, for ageing")
    counting = models.ForeignKey("StockCount", null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="+",
                                 help_text="Frozen while a count is in progress")

    class Meta:
        unique_together = [("product", "lot", "location")]
        ordering = ["location__name", "lot__expiry_date"]

    def __str__(self):
        return f"{self.product.name} {self.lot or ''} @ {self.location}: {self.quantity}"

    @property
    def available(self):
        return max(ZERO, self.quantity - self.reserved)


# ---------------------------------------------------------------------------
# Transfers
# ---------------------------------------------------------------------------
class Picking(CompanyOwned):
    """A transfer: a receipt, delivery, internal move or return."""

    RECEIPT, DELIVERY, INTERNAL, RETURN_IN, RETURN_OUT = (
        "receipt", "delivery", "internal", "return_in", "return_out")
    KINDS = [(RECEIPT, "Receipt"), (DELIVERY, "Delivery"), (INTERNAL, "Internal transfer"),
             (RETURN_IN, "Customer return"), (RETURN_OUT, "Return to vendor")]
    PREFIX = {RECEIPT: "IN", DELIVERY: "OUT", INTERNAL: "INT", RETURN_IN: "RET",
              RETURN_OUT: "RTV"}
    DRAFT, WAITING, READY, DONE, CANCELLED = "draft", "waiting", "ready", "done", "cancelled"
    STATES = [(DRAFT, "Draft"), (WAITING, "Waiting for stock"), (READY, "Ready"),
              (DONE, "Done"), (CANCELLED, "Cancelled")]

    name = models.CharField(max_length=40, db_index=True)
    kind = models.CharField(max_length=10, choices=KINDS)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="pickings")
    partner = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                on_delete=models.PROTECT, related_name="+")
    location_src = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+",
                                     verbose_name="from")
    location_dest = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+",
                                      verbose_name="to")
    scheduled_date = models.DateField(default=timezone.localdate)
    done_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT, db_index=True)
    origin = models.CharField(max_length=80, blank=True,
                              help_text="Source document, e.g. a purchase or sales order")
    note = models.TextField(blank=True)
    cold_chain_checked = models.BooleanField(
        default=False, help_text="Cold-chain packaging (ice packs, data logger) checked")
    return_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="returns")
    backorder_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="backorders")
    recall = models.ForeignKey("Recall", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="pickings")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    validated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")

    class Meta:
        ordering = ["-scheduled_date", "-id"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:picking", args=[self.pk])

    @property
    def is_incoming(self):
        return self.kind in (self.RECEIPT, self.RETURN_IN)

    @property
    def needs_cold_chain_check(self):
        return self.kind in (self.DELIVERY, self.RETURN_OUT) and any(
            m.product.is_cold_chain for m in self.moves.all())


class StockMove(models.Model):
    """Demand for one product in a transfer (or a standalone move such as a
    scrap or count adjustment). Lot detail is in ``MoveLine``."""

    DRAFT, WAITING, PARTIAL, ASSIGNED, DONE, CANCELLED = (
        "draft", "waiting", "partial", "assigned", "done", "cancelled")
    STATES = [(DRAFT, "Draft"), (WAITING, "Waiting"), (PARTIAL, "Partially available"),
              (ASSIGNED, "Available"), (DONE, "Done"), (CANCELLED, "Cancelled")]

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    picking = models.ForeignKey(Picking, null=True, blank=True, on_delete=models.CASCADE,
                                related_name="moves")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT,
                                related_name="stock_moves")
    quantity = models.DecimalField("Demand", **QTY)
    location_src = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+")
    location_dest = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+")
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT, db_index=True)
    reference = models.CharField(max_length=80, blank=True)
    date = models.DateTimeField(default=timezone.now)
    price_unit = models.DecimalField(
        max_digits=18, decimal_places=6, null=True, blank=True,
        help_text="Unit cost in the company currency for incoming stock (e.g. purchase price)")
    purchase_line = models.ForeignKey("purchase.PurchaseLine", null=True, blank=True,
                                      on_delete=models.SET_NULL, related_name="moves")
    sale_line = models.ForeignKey("sales.SaleLine", null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name="moves")
    restrict_lot = models.ForeignKey(Lot, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+", help_text="Move only this lot")
    origin_move = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="returned_moves",
                                    help_text="The move this one returns")
    required_shelf_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Only reserve lots with at least this many days left")
    customer = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+",
                                 help_text="Reserve only lots this customer may buy")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.reference or self.product}: {self.quantity}"

    @property
    def quantity_reserved(self):
        return self.lines.aggregate(t=Sum("quantity"))["t"] or ZERO

    @property
    def quantity_done(self):
        return self.lines.filter(done=True).aggregate(t=Sum("quantity"))["t"] or ZERO


class MoveLine(models.Model):
    """One lot of a move, from one location to another. Before the transfer
    is validated it is a reservation (or, on receipts, the lots entered);
    once ``done`` it is history."""

    move = models.ForeignKey(StockMove, on_delete=models.CASCADE, related_name="lines")
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(Lot, null=True, blank=True, on_delete=models.PROTECT,
                            related_name="move_lines")
    location_src = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+")
    location_dest = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(**QTY)
    done = models.BooleanField(default=False, db_index=True)
    date = models.DateTimeField(null=True, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    # Lot data typed on a receipt before the lot exists
    lot_name = models.CharField(max_length=60, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    manufacture_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.product.name} {self.lot or self.lot_name} {self.quantity}"

    @property
    def reference(self):
        return self.move.reference


# ---------------------------------------------------------------------------
# QA inspection
# ---------------------------------------------------------------------------
class QualityCheck(CompanyOwned):
    """Inspection of one lot held in quarantine: a vendor receipt or a
    customer return. Released stock moves to sellable storage; rejected stock
    is scrapped (write-off) or returned to the vendor."""

    RECEIPT, RETURN, RECALL = "receipt", "return", "recall"
    KINDS = [(RECEIPT, "Vendor receipt"), (RETURN, "Customer return"),
             (RECALL, "Recall / hold")]
    PENDING, PASSED, PARTIAL, FAILED = "pending", "passed", "partial", "failed"
    STATES = [(PENDING, "Waiting for QA"), (PASSED, "Released"),
              (PARTIAL, "Partly released"), (FAILED, "Rejected")]
    SCRAP, RETURN_VENDOR, KEEP = "scrap", "return", "keep"
    DISPOSITIONS = [(SCRAP, "Write off (scrap request)"), (RETURN_VENDOR, "Return to vendor"),
                    (KEEP, "Keep blocked in quarantine")]

    kind = models.CharField(max_length=10, choices=KINDS, default=RECEIPT)
    picking = models.ForeignKey(Picking, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="quality_checks")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="quality_checks")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+",
                                 help_text="Quarantine location holding the stock")
    quantity = models.DecimalField(**QTY)
    approved_qty = models.DecimalField(**QTY)
    rejected_qty = models.DecimalField(**QTY)
    reason = models.ForeignKey(ReasonCode, null=True, blank=True, on_delete=models.PROTECT,
                               limit_choices_to={"kind": "qa-reject"})
    disposition = models.CharField(max_length=8, choices=DISPOSITIONS, blank=True)
    storage_ok = models.BooleanField("Temperature / storage condition on arrival OK",
                                     default=True)
    documents_ok = models.BooleanField("Certificate of analysis and documents OK", default=True)
    low_shelf_life = models.BooleanField(default=False)
    notes = models.TextField(blank=True)
    state = models.CharField(max_length=10, choices=STATES, default=PENDING, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    inspected_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    inspected_at = models.DateTimeField(null=True, blank=True)
    release_picking = models.ForeignKey(Picking, null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["state", "-created_at"]

    def __str__(self):
        return f"QC-{self.pk:05d} {self.product.name} lot {self.lot}"

    def get_absolute_url(self):
        return reverse("inventory:qc", args=[self.pk])


# ---------------------------------------------------------------------------
# Cycle counts (Theis module 2)
# ---------------------------------------------------------------------------
class StockCount(CompanyOwned):
    FULL, CYCLE = "full", "cycle"
    TYPES = [(FULL, "Full count"), (CYCLE, "Cycle count")]
    SCOPE_WAREHOUSE, SCOPE_LOCATION, SCOPE_CATEGORY, SCOPE_LOTS = (
        "warehouse", "location", "category", "lots")
    SCOPES = [(SCOPE_WAREHOUSE, "Whole warehouse"), (SCOPE_LOCATION, "One location"),
              (SCOPE_CATEGORY, "Product category"), (SCOPE_LOTS, "Selected lots")]
    SCHEDULED, IN_PROGRESS, SUBMITTED, CLOSED, CANCELLED = (
        "draft", "in_progress", "submitted", "closed", "cancelled")
    STATES = [(SCHEDULED, "Scheduled"), (IN_PROGRESS, "Counting"), (SUBMITTED, "To reconcile"),
              (CLOSED, "Closed"), (CANCELLED, "Cancelled")]

    name = models.CharField(max_length=40)
    count_type = models.CharField(max_length=6, choices=TYPES, default=CYCLE)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    scope = models.CharField(max_length=10, choices=SCOPES, default=SCOPE_WAREHOUSE)
    location = models.ForeignKey(Location, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="+")
    category = models.ForeignKey("products.ProductCategory", null=True, blank=True,
                                 on_delete=models.PROTECT)
    scheduled_date = models.DateField(default=timezone.localdate)
    assigned_to = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=12, choices=STATES, default=SCHEDULED, db_index=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    accuracy = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True,
                                   help_text="% of lines counted right first time")
    adjustment_value = models.DecimalField(**MONEY)

    class Meta:
        ordering = ["-scheduled_date", "-id"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:count", args=[self.pk])


class StockCountLine(models.Model):
    PENDING, WITHIN, FLAGGED, AWAITING, POSTED, RECOUNT, REJECTED = (
        "pending", "within", "flagged", "awaiting_approval", "posted", "recount", "rejected")
    STATES = [(PENDING, "To count"), (WITHIN, "Within tolerance"), (FLAGGED, "Flagged"),
              (AWAITING, "Awaiting approval"), (POSTED, "Adjusted"), (RECOUNT, "Recount"),
              (REJECTED, "Rejected")]

    count = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(Lot, null=True, blank=True, on_delete=models.PROTECT,
                            related_name="+")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+")
    system_qty = models.DecimalField(**QTY)
    counted_qty = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    not_found = models.BooleanField(default=False)
    is_extra = models.BooleanField(default=False, help_text="Found during the count, not listed")
    extra_lot_name = models.CharField(max_length=60, blank=True)
    extra_expiry = models.DateField(null=True, blank=True)
    variance_qty = models.DecimalField(**QTY)
    variance_value = models.DecimalField(**MONEY)
    state = models.CharField(max_length=20, choices=STATES, default=PENDING)
    reason = models.ForeignKey(ReasonCode, null=True, blank=True, on_delete=models.PROTECT,
                               limit_choices_to={"kind": "count-variance"})
    recount_round = models.PositiveSmallIntegerField(default=0)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    decision_comment = models.CharField(max_length=255, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    move = models.ForeignKey(StockMove, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")

    class Meta:
        ordering = ["location__name", "product__name", "lot__name"]

    def __str__(self):
        return f"{self.count} {self.product.name} {self.lot or self.extra_lot_name}"


# ---------------------------------------------------------------------------
# Scrap and write-off (Theis module 4)
# ---------------------------------------------------------------------------
class Scrap(CompanyOwned):
    """A write-off request. Needs approval by the General Manager and QA
    (either order); the stock stays blocked while it is pending."""

    PENDING, APPROVED, REJECTED, CANCELLED, DISPOSED = (
        "pending", "approved", "rejected", "cancelled", "disposed")
    STATES = [(PENDING, "Waiting for approval"), (APPROVED, "Written off – awaiting disposal"),
              (REJECTED, "Rejected"), (CANCELLED, "Cancelled"), (DISPOSED, "Disposed")]
    DESTRUCTION, INCINERATION, RETURN_VENDOR, OTHER = (
        "destruction", "incineration", "return", "other")
    METHODS = [(DESTRUCTION, "Licensed destruction"), (INCINERATION, "Incineration"),
               (RETURN_VENDOR, "Return to vendor"), (OTHER, "Other")]

    name = models.CharField(max_length=40)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(Lot, null=True, blank=True, on_delete=models.PROTECT,
                            related_name="scraps")
    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(**QTY)
    reason = models.ForeignKey(ReasonCode, on_delete=models.PROTECT,
                               limit_choices_to={"kind": "write-off"})
    disposal_method = models.CharField(max_length=12, choices=METHODS, default=DESTRUCTION)
    notes = models.TextField(blank=True)
    state = models.CharField(max_length=10, choices=STATES, default=PENDING, db_index=True)
    requested_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(default=timezone.now)
    gm_approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="+")
    gm_approved_at = models.DateTimeField(null=True, blank=True)
    qa_approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="+")
    qa_approved_at = models.DateTimeField(null=True, blank=True)
    rejection_comment = models.CharField(max_length=255, blank=True)
    estimated_value = models.DecimalField(**MONEY)
    value = models.DecimalField("Write-off value at cost", **MONEY)
    move = models.ForeignKey(StockMove, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    disposal_date = models.DateField(null=True, blank=True)
    disposal_cost = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    certificate_ref = models.CharField("Disposal certificate", max_length=80, blank=True)
    quality_check = models.ForeignKey(QualityCheck, null=True, blank=True,
                                      on_delete=models.SET_NULL, related_name="scraps")
    recall = models.ForeignKey("Recall", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="scraps")

    class Meta:
        ordering = ["-requested_at"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:scrap", args=[self.pk])


# ---------------------------------------------------------------------------
# Expiry monitoring and the internal near-expiry route (Theis module 3)
# ---------------------------------------------------------------------------
class ExpiryAlert(CompanyOwned):
    NEAR_EXPIRY, BELOW_MIN, EXPIRED, ESCALATION, LOW_SHELF_RECEIPT = (
        "near_expiry", "below_min", "expired", "escalation", "low_shelf_receipt")
    KINDS = [(NEAR_EXPIRY, "Near expiry"), (BELOW_MIN, "Below minimum sellable shelf life"),
             (EXPIRED, "Expired"), (ESCALATION, "Escalated (no action)"),
             (LOW_SHELF_RECEIPT, "Low shelf life at receipt")]
    OPEN, ACTIONED, CLOSED = "open", "actioned", "closed"
    STATES = [(OPEN, "Open"), (ACTIONED, "Actioned"), (CLOSED, "Closed")]

    lot = models.ForeignKey(Lot, on_delete=models.CASCADE, related_name="alerts")
    kind = models.CharField(max_length=20, choices=KINDS)
    raised_on = models.DateField(default=timezone.localdate)
    days_to_expiry = models.IntegerField(null=True, blank=True)
    quantity = models.DecimalField(**QTY)
    state = models.CharField(max_length=10, choices=STATES, default=OPEN)

    class Meta:
        ordering = ["-raised_on", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.lot}"


class NearExpiryOffer(CompanyOwned):
    """An offer of a near-expiry lot to an existing customer (Theis UC-15)."""

    PENDING, ACCEPTED, DECLINED = "pending", "accepted", "declined"
    OUTCOMES = [(PENDING, "Waiting for answer"), (ACCEPTED, "Accepted"),
                (DECLINED, "Declined")]

    lot = models.ForeignKey(Lot, on_delete=models.CASCADE, related_name="offers")
    customer = models.ForeignKey("contacts.Partner", on_delete=models.PROTECT,
                                 related_name="+")
    quantity = models.DecimalField(**QTY)
    unit_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    outcome = models.CharField(max_length=10, choices=OUTCOMES, default=PENDING)
    note = models.CharField(max_length=255, blank=True)
    offered_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    offered_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-offered_at"]

    def __str__(self):
        return f"Offer of {self.lot} to {self.customer}"


# ---------------------------------------------------------------------------
# Recalls
# ---------------------------------------------------------------------------
class Recall(CompanyOwned):
    OPEN, CLOSED = "open", "closed"
    STATES = [(OPEN, "Open"), (CLOSED, "Closed")]
    MANUFACTURER, AUTHORITY, INTERNAL = "manufacturer", "authority", "internal"
    SOURCES = [(MANUFACTURER, "Manufacturer"), (AUTHORITY, "Regulatory authority"),
               (INTERNAL, "Internal QA")]

    name = models.CharField(max_length=40)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    lots = models.ManyToManyField(Lot, related_name="recalls")
    source = models.CharField(max_length=12, choices=SOURCES, default=MANUFACTURER)
    reason = models.TextField()
    authority_ref = models.CharField("Authority / manufacturer reference", max_length=80,
                                     blank=True)
    state = models.CharField(max_length=8, choices=STATES, default=OPEN)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    closing_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:recall", args=[self.pk])


# ---------------------------------------------------------------------------
# Valuation and landed costs
# ---------------------------------------------------------------------------
class ValuationLayer(models.Model):
    """Value of stock entering (positive) or leaving (negative) the company's
    own storage. Incoming layers keep what is left of them (``remaining_*``)
    for FIFO and average costing."""

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT,
                                related_name="valuation_layers")
    move = models.ForeignKey(StockMove, null=True, blank=True, on_delete=models.PROTECT,
                             related_name="layers")
    lot = models.ForeignKey(Lot, null=True, blank=True, on_delete=models.SET_NULL,
                            related_name="+")
    date = models.DateTimeField(default=timezone.now, db_index=True)
    quantity = models.DecimalField(**QTY)
    unit_cost = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    value = models.DecimalField(**MONEY)
    remaining_qty = models.DecimalField(**QTY)
    remaining_value = models.DecimalField(**MONEY)
    description = models.CharField(max_length=200, blank=True)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE,
                               related_name="adjustments",
                               help_text="The layer a landed cost adjusts")
    landed_cost = models.ForeignKey("LandedCost", null=True, blank=True,
                                    on_delete=models.PROTECT, related_name="layers")
    accounted = models.BooleanField(default=False,
                                    help_text="A journal entry was posted for this layer")

    class Meta:
        ordering = ["date", "id"]

    def __str__(self):
        return f"{self.product.name} {self.quantity} @ {self.unit_cost}"


class LandedCost(CompanyOwned):
    """Extra import costs (freight, insurance, customs, clearance) added to
    the value of one or more receipts."""

    QUANTITY, VALUE, EQUAL = "quantity", "value", "equal"
    SPLITS = [(QUANTITY, "By quantity"), (VALUE, "By value"), (EQUAL, "Equally per line")]
    DRAFT, POSTED, CANCELLED = "draft", "posted", "cancelled"
    STATES = [(DRAFT, "Draft"), (POSTED, "Posted"), (CANCELLED, "Cancelled")]

    name = models.CharField(max_length=40)
    date = models.DateField(default=timezone.localdate)
    pickings = models.ManyToManyField(Picking, related_name="landed_costs",
                                      limit_choices_to={"kind": "receipt", "state": "done"})
    split_method = models.CharField(max_length=10, choices=SPLITS, default=VALUE)
    vendor = models.ForeignKey("contacts.Partner", null=True, blank=True,
                               on_delete=models.SET_NULL, related_name="+",
                               help_text="Forwarder, insurer or customs broker")
    reference = models.CharField(max_length=80, blank=True,
                                 help_text="Bill or customs declaration number")
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("inventory:landed_cost", args=[self.pk])

    @property
    def total(self):
        return self.lines.aggregate(t=Sum("amount"))["t"] or ZERO


class LandedCostLine(models.Model):
    FREIGHT, INSURANCE, CUSTOMS, CLEARANCE, OTHER = (
        "freight", "insurance", "customs", "clearance", "other")
    TYPES = [(FREIGHT, "Freight"), (INSURANCE, "Insurance"), (CUSTOMS, "Customs duty"),
             (CLEARANCE, "Clearance and handling"), (OTHER, "Other")]

    landed_cost = models.ForeignKey(LandedCost, on_delete=models.CASCADE, related_name="lines")
    cost_type = models.CharField(max_length=10, choices=TYPES, default=FREIGHT)
    description = models.CharField(max_length=120, blank=True)
    amount = models.DecimalField("Amount (company currency)", max_digits=16, decimal_places=2)

    def __str__(self):
        return f"{self.get_cost_type_display()} {self.amount}"


class LandedCostAllocation(models.Model):
    """How much of a landed cost went to one receipt move."""

    landed_cost = models.ForeignKey(LandedCost, on_delete=models.CASCADE,
                                    related_name="allocations")
    move = models.ForeignKey(StockMove, on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(**MONEY)
    in_stock_amount = models.DecimalField(**MONEY)
    sold_amount = models.DecimalField(**MONEY)

