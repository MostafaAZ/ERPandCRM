"""Demand forecasting and purchase planning (from the Theis prototype's
module 5): sales history (imported for the time before go-live, plus the
ERP's own deliveries), monthly forecasts by product and region, and purchase
plans that net stock, open orders and expiring stock, round up to the
vendor's MOQ and go to the General Manager for approval."""
from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.models import CompanyOwned, Region

User = settings.AUTH_USER_MODEL


class HistoryImport(CompanyOwned):
    PREVIEW, IMPORTED, CANCELLED = "preview", "imported", "cancelled"
    STATES = [(PREVIEW, "Waiting for confirmation"), (IMPORTED, "Imported"),
              (CANCELLED, "Cancelled")]

    file_name = models.CharField(max_length=200)
    uploaded_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    uploaded_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=10, choices=STATES, default=PREVIEW)
    rows_total = models.PositiveIntegerField(default=0)
    rows_accepted = models.PositiveIntegerField(default=0)
    rows_corrected = models.PositiveIntegerField(default=0)
    rows_rejected = models.PositiveIntegerField(default=0)
    messages = models.JSONField(default=list, blank=True)
    staged_rows = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"Import {self.pk}: {self.file_name}"

    def get_absolute_url(self):
        return reverse("planning:import", args=[self.pk])


class SalesHistory(CompanyOwned):
    """Monthly sales from before go-live (or from another system)."""

    period = models.DateField(help_text="First day of the month", db_index=True)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.PROTECT)
    customer = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+")
    customer_name = models.CharField(max_length=160, blank=True)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(max_digits=16, decimal_places=4)
    amount = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    order_ref = models.CharField(max_length=60, blank=True)
    source = models.ForeignKey(HistoryImport, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="records")

    class Meta:
        ordering = ["-period", "product__name"]
        verbose_name_plural = "sales history"


class Forecast(CompanyOwned):
    name = models.CharField(max_length=40)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    horizon_months = models.PositiveSmallIntegerField(default=6)
    start_period = models.DateField()
    category = models.ForeignKey("products.ProductCategory", null=True, blank=True,
                                 on_delete=models.SET_NULL)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("planning:forecast", args=[self.pk])


class ForecastProduct(models.Model):
    SEASONAL, MOVING_AVG, MANUAL = "seasonal_es", "moving_avg", "manual"
    METHODS = [(SEASONAL, "Seasonal exponential smoothing"),
               (MOVING_AVG, "6-month moving average"), (MANUAL, "Manual estimate")]

    forecast = models.ForeignKey(Forecast, on_delete=models.CASCADE, related_name="products")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.PROTECT)
    method = models.CharField(max_length=12, choices=METHODS)
    history_months = models.PositiveSmallIntegerField(default=0)
    mape = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    low_confidence = models.BooleanField(default=False)
    insufficient_history = models.BooleanField(default=False)
    manual_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["product__name", "region__name"]

    @property
    def total(self):
        return sum(ln.quantity for ln in self.lines.all())


class ForecastLine(models.Model):
    forecast_product = models.ForeignKey(ForecastProduct, on_delete=models.CASCADE,
                                         related_name="lines")
    period = models.DateField()
    quantity = models.DecimalField(max_digits=16, decimal_places=2)

    class Meta:
        ordering = ["period"]


class PurchasePlan(CompanyOwned):
    DRAFT, SUBMITTED, APPROVED, RETURNED, REJECTED, ORDERED = (
        "draft", "submitted", "approved", "returned", "rejected", "ordered")
    STATES = [(DRAFT, "Draft"), (SUBMITTED, "Submitted"), (APPROVED, "Approved"),
              (RETURNED, "Returned for revision"), (REJECTED, "Rejected"),
              (ORDERED, "RFQs created")]

    name = models.CharField(max_length=40)
    forecast = models.ForeignKey(Forecast, on_delete=models.PROTECT, related_name="plans")
    period_label = models.CharField(max_length=40, help_text="e.g. 2027-Q1")
    prepared_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    decision_comment = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("planning:plan", args=[self.pk])

    @property
    def total_value(self):
        return sum((ln.line_value for ln in self.lines.all()), 0)

    @property
    def total_surplus_value(self):
        return sum((ln.moq_surplus_value for ln in self.lines.all()), 0)


class PurchasePlanLine(models.Model):
    PENDING, APPROVED, RETURNED, REJECTED = "pending", "approved", "returned", "rejected"
    STATES = [(PENDING, "Pending"), (APPROVED, "Approved"), (RETURNED, "Returned"),
              (REJECTED, "Rejected")]
    D = dict(max_digits=16, decimal_places=2, default=0)

    plan = models.ForeignKey(PurchasePlan, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    vendor = models.ForeignKey("contacts.Partner", null=True, blank=True,
                               on_delete=models.PROTECT, related_name="+")
    unit_cost = models.DecimalField("Unit cost (company currency)", max_digits=18,
                                    decimal_places=4, default=0)
    lead_time_days = models.PositiveIntegerField(default=0)
    forecast_qty = models.DecimalField("Demand over lead time and cover", **D)
    safety_stock = models.DecimalField(**D)
    usable_stock = models.DecimalField(**D)
    excluded_stock = models.DecimalField("Stock that will reach near expiry first", **D)
    open_po_qty = models.DecimalField("On order", **D)
    recommended_qty = models.DecimalField(**D)
    moq = models.DecimalField("MOQ", **D)
    rounded_qty = models.DecimalField("Rounded to MOQ", **D)
    moq_surplus_qty = models.DecimalField("MOQ surplus", **D)
    moq_surplus_value = models.DecimalField(**D)
    projected_left_at_expiry = models.DecimalField(**D)
    final_qty = models.DecimalField(**D)
    override_reason = models.CharField(max_length=255, blank=True)
    at_risk = models.BooleanField(default=False)
    state = models.CharField(max_length=10, choices=STATES, default=PENDING)
    gm_comment = models.CharField(max_length=255, blank=True)
    purchase_line = models.ForeignKey("purchase.PurchaseLine", null=True, blank=True,
                                      on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["product__name"]

    @property
    def is_overridden(self):
        return self.final_qty != self.rounded_qty

    @property
    def line_value(self):
        return self.final_qty * self.unit_cost
