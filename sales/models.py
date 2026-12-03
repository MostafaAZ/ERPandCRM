"""Sales: price lists, customer commercial terms (price list, payment
terms, credit limit), quotations and sales orders, deliveries (through
inventory), invoices and credit notes (through accounting)."""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.models import CompanyOwned, Currency

User = settings.AUTH_USER_MODEL
ZERO = Decimal(0)
AMOUNT = dict(max_digits=18, decimal_places=2, default=0)
QTY = dict(max_digits=16, decimal_places=4, default=0)


class Pricelist(CompanyOwned):
    """Prices for a group of customers. A product's price is the first
    matching rule: product before category before "all products", the
    highest minimum quantity reached first."""

    name = models.CharField(max_length=80)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    is_active = models.BooleanField(default=True)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("sales:pricelist", args=[self.pk])


class PricelistItem(models.Model):
    FIXED, DISCOUNT = "fixed", "discount"
    KINDS = [(FIXED, "Fixed price"), (DISCOUNT, "Discount on the sales price (%)")]

    pricelist = models.ForeignKey(Pricelist, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey("products.Product", null=True, blank=True,
                                on_delete=models.CASCADE, related_name="+")
    category = models.ForeignKey("products.ProductCategory", null=True, blank=True,
                                 on_delete=models.CASCADE, related_name="+",
                                 help_text="Empty product and category: every product")
    min_qty = models.DecimalField("Minimum quantity", max_digits=16, decimal_places=4,
                                  default=0)
    kind = models.CharField(max_length=10, choices=KINDS, default=DISCOUNT)
    value = models.DecimalField(max_digits=18, decimal_places=4,
                                help_text="The price, or the discount in percent")
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["pricelist", "-min_qty", "id"]

    def __str__(self):
        what = self.product or self.category or "All products"
        how = f"{self.value:g}" if self.kind == self.FIXED else f"-{self.value:g}%"
        return f"{what}: {how}" + (f" from {self.min_qty:g}" if self.min_qty else "")

    @property
    def specificity(self):
        return 2 if self.product_id else 1 if self.category_id else 0


class CustomerTerms(CompanyOwned):
    """A customer's commercial terms in one company."""

    partner = models.ForeignKey("contacts.Partner", on_delete=models.CASCADE,
                                related_name="sales_terms")
    pricelist = models.ForeignKey(Pricelist, null=True, blank=True, on_delete=models.SET_NULL)
    payment_term = models.ForeignKey("accounting.PaymentTerm", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    credit_limit = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True,
                                       help_text="Company currency. Empty: no limit")
    on_hold = models.BooleanField("Credit hold", default=False,
                                  help_text="No new orders can be confirmed")
    hold_reason = models.CharField(max_length=255, blank=True)
    min_shelf_life_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Shelf life the customer requires on delivery, "
                                         "if more than the product's minimum")
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        unique_together = [("company", "partner")]
        verbose_name_plural = "customer terms"

    def __str__(self):
        return f"Terms of {self.partner}"


class SaleOrder(CompanyOwned):
    DRAFT, SENT, TO_APPROVE, SALE, DONE, CANCELLED = (
        "draft", "sent", "to_approve", "sale", "done", "cancelled")
    STATES = [(DRAFT, "Quotation"), (SENT, "Quotation sent"),
              (TO_APPROVE, "Waiting for approval"), (SALE, "Sales order"), (DONE, "Done"),
              (CANCELLED, "Cancelled")]

    name = models.CharField(max_length=40, db_index=True)
    customer = models.ForeignKey("contacts.Partner", on_delete=models.PROTECT, related_name="+")
    delivery_address = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                         on_delete=models.SET_NULL, related_name="+")
    client_order_ref = models.CharField("Customer reference", max_length=80, blank=True)
    state = models.CharField(max_length=12, choices=STATES, default=DRAFT)
    date_order = models.DateField(default=timezone.localdate)
    validity_date = models.DateField("Valid until", null=True, blank=True)
    commitment_date = models.DateField("Delivery date", null=True, blank=True)
    salesperson = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")
    pricelist = models.ForeignKey(Pricelist, null=True, blank=True, on_delete=models.SET_NULL)
    payment_term = models.ForeignKey("accounting.PaymentTerm", null=True, blank=True,
                                     on_delete=models.PROTECT, related_name="+")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    warehouse = models.ForeignKey("inventory.Warehouse", on_delete=models.PROTECT,
                                  related_name="+")
    origin = models.CharField("Source", max_length=120, blank=True,
                              help_text='e.g. "CRM opportunity OPP/2026/00012"')
    note = models.TextField("Terms and notes", blank=True)
    amount_untaxed = models.DecimalField(**AMOUNT)
    amount_tax = models.DecimalField(**AMOUNT)
    amount_total = models.DecimalField(**AMOUNT)
    amount_total_company = models.DecimalField(**AMOUNT)
    approval_reasons = models.JSONField(default=list, blank=True)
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
        return reverse("sales:order", args=[self.pk])

    @property
    def is_quotation(self):
        return self.state in (self.DRAFT, self.SENT, self.TO_APPROVE)

    def delivery_status(self):
        lines = [ln for ln in self.lines.all() if ln.product.product_type == "goods"]
        if not lines or self.is_quotation or self.state == self.CANCELLED:
            return ""
        if all(ln.qty_delivered >= ln.quantity for ln in lines):
            return "delivered"
        return "partial" if any(ln.qty_delivered for ln in lines) else "waiting"

    def invoice_status(self):
        if self.is_quotation or self.state == self.CANCELLED:
            return ""
        lines = list(self.lines.all())
        if lines and all(ln.qty_invoiced >= ln.quantity for ln in lines):
            return "invoiced"
        if any(ln.qty_to_invoice > 0 for ln in lines):
            return "to_invoice"
        return "partial" if any(ln.qty_invoiced for ln in lines) else "nothing"


class SaleLine(models.Model):
    order = models.ForeignKey(SaleOrder, on_delete=models.CASCADE, related_name="lines")
    sequence = models.PositiveIntegerField(default=10)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    description = models.CharField(max_length=255, blank=True)
    lot = models.ForeignKey("inventory.Lot", null=True, blank=True, on_delete=models.PROTECT,
                            related_name="+", help_text="Deliver from this lot only "
                                                         "(e.g. a near-expiry offer)")
    quantity = models.DecimalField(max_digits=16, decimal_places=4)
    price_unit = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    list_price = models.DecimalField("Price list price", max_digits=18, decimal_places=4,
                                     default=0)
    discount = models.DecimalField("Discount (%)", max_digits=6, decimal_places=2, default=0)
    taxes = models.ManyToManyField("accounting.Tax", blank=True, related_name="+")
    subtotal = models.DecimalField(**AMOUNT)
    total = models.DecimalField(**AMOUNT)
    qty_delivered = models.DecimalField(**QTY)
    qty_invoiced = models.DecimalField(**QTY)
    invoice_lines = models.ManyToManyField("accounting.InvoiceLine", blank=True,
                                           related_name="sale_lines")

    class Meta:
        ordering = ["sequence", "id"]

    def __str__(self):
        return f"{self.order} – {self.product}"

    @property
    def net_price(self):
        return self.price_unit * (1 - self.discount / 100)

    @property
    def effective_discount(self):
        """Total discount against the price list, in percent (a lower unit
        price counts as a discount too)."""
        if not self.list_price:
            return self.discount
        return (100 - self.net_price * 100 / self.list_price).quantize(Decimal("0.01"))

    @property
    def qty_to_invoice(self):
        basis = self.qty_delivered if self.product.product_type == "goods" else self.quantity
        return max(ZERO, basis - self.qty_invoiced)
