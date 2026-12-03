"""Products with the data an animal-health company needs: lot and expiry
tracking, storage conditions (cold chain), target species with withdrawal
periods, active ingredients, prescription and controlled status, and
registrations by country.

Purchasing data (vendors, MOQ, lead times, vendor prices) belongs to the
purchase app; stock belongs to the inventory app.
"""
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from core.models import CompanyOwned, Country, RegulatoryAuthority, Species, Uom


class StorageCondition(models.TextChoices):
    AMBIENT = "ambient", "Ambient (below 25°C)"
    COOL = "cool", "Cool (8–15°C)"
    REFRIGERATED = "refrigerated", "Refrigerated (2–8°C)"
    FROZEN = "frozen", "Frozen (−20°C or below)"


COLD_CHAIN = (StorageCondition.REFRIGERATED, StorageCondition.FROZEN)


class ProductCategory(models.Model):
    name = models.CharField(max_length=80)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                               related_name="children")
    is_regulated = models.BooleanField(
        default=True, help_text="Products need a registration to be sold and the customer "
                                "needs a valid licence (e.g. vaccines, medicines).")
    is_expiring = models.BooleanField(
        default=True, help_text="Products expire, so stock is tracked by lot and expiry date.")
    is_active = models.BooleanField(default=True)
    # Added by the ERP (stock valuation). Additive: default FIFO.
    FIFO, AVERAGE = "fifo", "average"
    COST_METHODS = [(FIFO, "First in, first out (FIFO)"), (AVERAGE, "Average cost")]
    cost_method = models.CharField(max_length=8, choices=COST_METHODS, default=FIFO,
                                   help_text="How stock of this category is valued")

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "product categories"
        unique_together = [("parent", "name")]

    def __str__(self):
        return f"{self.parent} / {self.name}" if self.parent_id else self.name


class DosageForm(models.Model):
    """e.g. injectable solution, oral powder, premix, bolus, spray."""

    name = models.CharField(max_length=60, unique=True)
    name_ar = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Product(CompanyOwned):
    GOODS, SERVICE, CONSUMABLE = "goods", "service", "consumable"
    TYPES = [(GOODS, "Goods (stock tracked)"), (CONSUMABLE, "Consumable (not tracked)"),
             (SERVICE, "Service")]
    NONE, LOT, SERIAL = "none", "lot", "serial"
    TRACKING = [(NONE, "No tracking"), (LOT, "By lot / batch"), (SERIAL, "By serial number")]

    sku = models.CharField("Internal reference", max_length=40)
    barcode = models.CharField(max_length=40, blank=True, db_index=True)
    name = models.CharField(max_length=160)
    name_ar = models.CharField("Arabic name", max_length=160, blank=True)
    product_type = models.CharField(max_length=12, choices=TYPES, default=GOODS)
    category = models.ForeignKey(ProductCategory, on_delete=models.PROTECT,
                                 related_name="products")
    uom = models.ForeignKey(Uom, on_delete=models.PROTECT, related_name="+",
                            verbose_name="unit of measure")
    purchase_uom = models.ForeignKey(Uom, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+", verbose_name="purchase unit",
                                     help_text="Leave empty to buy in the same unit.")
    pack_size = models.CharField(max_length=60, blank=True, help_text="e.g. 100 ml vial, 1000 doses")
    list_price = models.DecimalField("Sales price", max_digits=14, decimal_places=2, default=0,
                                     help_text="In the company currency, before tax")
    standard_cost = models.DecimalField("Cost", max_digits=14, decimal_places=4, default=0)

    tracking = models.CharField(max_length=6, choices=TRACKING, default=LOT)
    use_expiry = models.BooleanField("Track expiry dates", default=True)
    shelf_life_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Typical shelf life from manufacture")
    min_shelf_life_on_receipt_days = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Warn QA when a received lot has less remaining shelf life")
    min_shelf_life_on_sale_days = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Lots with less remaining shelf life are not allocated to sales")
    storage = models.CharField(max_length=12, choices=StorageCondition.choices,
                               default=StorageCondition.AMBIENT)

    dosage_form = models.ForeignKey(DosageForm, null=True, blank=True,
                                    on_delete=models.SET_NULL)
    route = models.CharField("Route of administration", max_length=60, blank=True)
    prescription_only = models.BooleanField(default=False)
    controlled = models.BooleanField("Controlled substance", default=False)
    hazardous = models.BooleanField(default=False)
    manufacturer = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    country_of_origin = models.ForeignKey(Country, null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name="+")
    hs_code = models.CharField("HS code", max_length=20, blank=True)

    description = models.TextField(blank=True)
    image = models.FileField(upload_to="products/", blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        unique_together = [("company", "sku")]

    def __str__(self):
        return f"[{self.sku}] {self.name}"

    def clean(self):
        if self.product_type != self.GOODS and self.tracking != self.NONE:
            raise ValidationError({"tracking": "Only stock-tracked goods can be tracked by "
                                               "lot or serial number."})
        if self.use_expiry and self.tracking == self.NONE:
            raise ValidationError({"use_expiry": "Expiry dates need lot or serial tracking."})
        if self.purchase_uom_id and self.uom_id and \
                self.purchase_uom.category_id != self.uom.category_id:
            raise ValidationError({"purchase_uom": "The purchase unit must be in the same "
                                                   "category as the unit of measure."})

    @property
    def is_cold_chain(self):
        return self.storage in COLD_CHAIN

    @property
    def is_regulated(self):
        return self.category.is_regulated

    def registration_in(self, country, on_date=None):
        """The active, in-date registration for a country, or None."""
        on_date = on_date or timezone.localdate()
        return self.registrations.filter(
            country=country, status=ProductRegistration.ACTIVE).filter(
            models.Q(expiry_date__isnull=True) | models.Q(expiry_date__gte=on_date)).first()

    def is_registered_in(self, country, on_date=None):
        return not self.is_regulated or self.registration_in(country, on_date) is not None

    def max_withdrawal_days(self, kind="meat"):
        field = {"meat": "meat_days", "milk": "milk_days", "eggs": "egg_days"}[kind]
        values = [getattr(s, field) for s in self.target_species.all()
                  if getattr(s, field) is not None]
        return max(values) if values else None

    def sale_blockers(self, customer, on_date=None, expiry_date=None):
        """Reasons this product cannot be sold to ``customer`` (a contacts.Partner).
        Empty list means it can be sold. ``expiry_date``: of the lot to sell."""
        on_date = on_date or timezone.localdate()
        partner = customer.commercial_partner
        reasons = []
        country = partner.country or self.company.country
        if not self.is_registered_in(country, on_date):
            reasons.append(f"{self.name} is not registered in {country}.")
        if self.is_regulated and not partner.can_buy_regulated(on_date):
            missing = ", ".join(str(t) for t in partner.missing_licences_to_buy(on_date))
            reasons.append(f"{partner} has no valid {missing}.")
        if self.is_cold_chain and not partner.cold_chain_capable:
            reasons.append(f"{partner} cannot receive cold-chain products.")
        if expiry_date is not None and self.min_shelf_life_on_sale_days is not None and \
                expiry_date < on_date + timedelta(days=self.min_shelf_life_on_sale_days):
            reasons.append(f"Less than {self.min_shelf_life_on_sale_days} days of shelf life "
                           f"left.")
        return reasons


class ProductIngredient(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="ingredients")
    substance = models.CharField(max_length=120)
    strength = models.CharField(max_length=60, blank=True, help_text="e.g. 200 mg/ml")

    class Meta:
        ordering = ["substance"]

    def __str__(self):
        return f"{self.substance} {self.strength}".strip()


class ProductSpecies(models.Model):
    """A target species, with withdrawal periods for food products."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE,
                                related_name="target_species")
    species = models.ForeignKey(Species, on_delete=models.PROTECT)
    dosage = models.CharField(max_length=120, blank=True)
    meat_days = models.PositiveIntegerField("Meat withdrawal (days)", null=True, blank=True)
    milk_days = models.PositiveIntegerField("Milk withdrawal (days)", null=True, blank=True)
    egg_days = models.PositiveIntegerField("Egg withdrawal (days)", null=True, blank=True)

    class Meta:
        unique_together = [("product", "species")]
        verbose_name_plural = "product species"

    def __str__(self):
        return f"{self.product.name} – {self.species}"


class ProductRegistration(models.Model):
    """Marketing authorisation of a product in a country."""

    ACTIVE, PENDING, SUSPENDED, EXPIRED = "active", "pending", "suspended", "expired"
    STATUSES = [(ACTIVE, "Active"), (PENDING, "Pending"), (SUSPENDED, "Suspended"),
                (EXPIRED, "Expired")]

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="registrations")
    country = models.ForeignKey(Country, on_delete=models.PROTECT)
    authority = models.ForeignKey(RegulatoryAuthority, null=True, blank=True,
                                  on_delete=models.SET_NULL)
    registration_no = models.CharField(max_length=60)
    status = models.CharField(max_length=10, choices=STATUSES, default=ACTIVE)
    issue_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    certificate = models.FileField(upload_to="registrations/", blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("product", "country")]
        ordering = ["product__name"]

    def __str__(self):
        return f"{self.product.name} – {self.country} {self.registration_no}"

    @property
    def days_to_expiry(self):
        if self.expiry_date is None:
            return None
        return (self.expiry_date - timezone.localdate()).days
