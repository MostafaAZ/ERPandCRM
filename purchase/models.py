"""Purchase: vendor prices (with minimum order quantity and lead time),
requests for quotation and purchase orders with import details, receipts
(through inventory) and vendor bills (through accounting)."""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.models import CompanyOwned, Country, Currency

User = settings.AUTH_USER_MODEL
ZERO = Decimal(0)
AMOUNT = dict(max_digits=18, decimal_places=2, default=0)
QTY = dict(max_digits=16, decimal_places=4, default=0)

INCOTERMS = [("EXW", "EXW – Ex works"), ("FCA", "FCA – Free carrier"),
             ("FAS", "FAS – Free alongside ship"), ("FOB", "FOB – Free on board"),
             ("CFR", "CFR – Cost and freight"),
             ("CIF", "CIF – Cost, insurance and freight"),
             ("CPT", "CPT – Carriage paid to"), ("CIP", "CIP – Carriage and insurance paid to"),
             ("DAP", "DAP – Delivered at place"), ("DPU", "DPU – Delivered at place unloaded"),
             ("DDP", "DDP – Delivered duty paid")]
SHIPPING = [("air", "Air freight"), ("sea", "Sea freight"), ("road", "Road"),
            ("courier", "Courier"), ("local", "Local delivery")]


class VendorPrice(CompanyOwned):
    """A vendor's price for a product, with its minimum order quantity (MOQ)
    and lead time. The first matching line (lowest priority number) is the
    preferred vendor."""

    vendor = models.ForeignKey("contacts.Partner", on_delete=models.CASCADE,
                               related_name="vendor_prices")
    product = models.ForeignKey("products.Product", on_delete=models.CASCADE,
                                related_name="vendor_prices")
    vendor_code = models.CharField("Vendor's product code", max_length=60, blank=True)
    price = models.DecimalField(max_digits=18, decimal_places=4)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    min_qty = models.DecimalField("Minimum order quantity (MOQ)", max_digits=16,
                                  decimal_places=4, default=1)
    order_multiple = models.DecimalField(
        max_digits=16, decimal_places=4, default=1,
        help_text="Orders are rounded up to a multiple of this (e.g. a pallet or carton)")
    lead_time_days = models.PositiveIntegerField(
        default=30, help_text="Days from order to arrival in the warehouse")
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=10, help_text="Lower comes first")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["product__name", "priority", "price"]

    def __str__(self):
        return f"{self.vendor} – {self.product}: {self.price} {self.currency}"


class PurchaseOrder(CompanyOwned):
    RFQ, SENT, TO_APPROVE, PURCHASE, DONE, CANCELLED = (
        "rfq", "sent", "to_approve", "purchase", "done", "cancelled")
    STATES = [(RFQ, "Request for quotation"), (SENT, "RFQ sent"),
              (TO_APPROVE, "Waiting for approval"), (PURCHASE, "Purchase order"),
              (DONE, "Done"), (CANCELLED, "Cancelled")]

    name = models.CharField(max_length=40, db_index=True)
    vendor = models.ForeignKey("contacts.Partner", on_delete=models.PROTECT, related_name="+")
    vendor_ref = models.CharField("Vendor reference", max_length=80, blank=True,
                                  help_text="Vendor's quotation or proforma number")
    state = models.CharField(max_length=12, choices=STATES, default=RFQ)
    date_order = models.DateField(default=timezone.localdate)
    date_planned = models.DateField("Expected arrival", null=True, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    payment_term = models.ForeignKey("accounting.PaymentTerm", null=True, blank=True,
                                     on_delete=models.PROTECT, related_name="+")
    warehouse = models.ForeignKey("inventory.Warehouse", on_delete=models.PROTECT,
                                  related_name="+")
    origin = models.CharField("Source", max_length=120, blank=True,
                              help_text="e.g. the purchase plan that asked for it")
    notes = models.TextField("Terms and notes", blank=True)
    # Import details
    incoterm = models.CharField(max_length=3, choices=INCOTERMS, blank=True)
    incoterm_place = models.CharField("Named place", max_length=80, blank=True)
    shipping_mode = models.CharField(max_length=10, choices=SHIPPING, blank=True)
    country_of_origin = models.ForeignKey(Country, null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name="+")
    port_of_entry = models.CharField(max_length=80, blank=True)
    import_permit_no = models.CharField("Import permit number", max_length=60, blank=True)
    import_permit_expiry = models.DateField(null=True, blank=True)
    # Totals in the order currency, and the total in company currency
    amount_untaxed = models.DecimalField(**AMOUNT)
    amount_tax = models.DecimalField(**AMOUNT)
    amount_total = models.DecimalField(**AMOUNT)
    amount_total_company = models.DecimalField(**AMOUNT)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date_order", "-id"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("purchase:order", args=[self.pk])

    @property
    def is_import(self):
        return bool(self.vendor.country_id and self.vendor.country_id != self.company.country_id)

    @property
    def is_rfq(self):
        return self.state in (self.RFQ, self.SENT, self.TO_APPROVE)

    def receipt_status(self):
        lines = [ln for ln in self.lines.all() if ln.product.product_type == "goods"]
        if not lines or self.is_rfq:
            return ""
        if all(ln.qty_received >= ln.quantity for ln in lines):
            return "received"
        return "partial" if any(ln.qty_received for ln in lines) else "waiting"

    def bill_status(self):
        if self.is_rfq or self.state == self.CANCELLED:
            return ""
        lines = list(self.lines.all())
        if all(ln.qty_billed >= ln.quantity for ln in lines):
            return "billed"
        if any(ln.qty_to_bill > 0 for ln in lines):
            return "to_bill"
        return "partial" if any(ln.qty_billed for ln in lines) else "nothing"


class PurchaseLine(models.Model):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    sequence = models.PositiveIntegerField(default=10)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(max_digits=16, decimal_places=4)
    price_unit = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    discount = models.DecimalField("Discount (%)", max_digits=6, decimal_places=2, default=0)
    taxes = models.ManyToManyField("accounting.Tax", blank=True, related_name="+")
    date_planned = models.DateField(null=True, blank=True)
    subtotal = models.DecimalField(**AMOUNT)
    total = models.DecimalField(**AMOUNT)
    qty_received = models.DecimalField(**QTY)
    qty_billed = models.DecimalField(**QTY)
    invoice_lines = models.ManyToManyField("accounting.InvoiceLine", blank=True,
                                           related_name="purchase_lines")
    plan_ref = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["sequence", "id"]

    def __str__(self):
        return f"{self.order} – {self.product}"

    @property
    def net_price(self):
        return self.price_unit * (1 - self.discount / 100)

    @property
    def qty_to_bill(self):
        basis = self.qty_received if self.product.product_type == "goods" else self.quantity
        return max(ZERO, basis - self.qty_billed)

    @property
    def qty_open(self):
        """Ordered and not yet received (for planning)."""
        if self.order.state not in (PurchaseOrder.PURCHASE,):
            return ZERO
        return max(ZERO, self.quantity - self.qty_received)
