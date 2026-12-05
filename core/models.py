"""Shared foundation models: companies, users and roles, reference data
(countries, regions, currencies, units of measure, species, regulatory
authorities), business rules, sequences, audit trail, notifications and
reminders."""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone


# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------
class Currency(models.Model):
    code = models.CharField(max_length=3, unique=True, help_text="ISO 4217, e.g. EGP")
    name = models.CharField(max_length=60)
    symbol = models.CharField(max_length=8, blank=True)
    decimal_places = models.PositiveSmallIntegerField(default=2)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        verbose_name_plural = "currencies"

    def __str__(self):
        return self.code

    def round(self, amount):
        q = Decimal(1).scaleb(-self.decimal_places)
        return Decimal(amount).quantize(q, rounding=ROUND_HALF_UP)


class Country(models.Model):
    code = models.CharField(max_length=2, unique=True, help_text="ISO 3166-1 alpha-2")
    name = models.CharField(max_length=80)
    name_ar = models.CharField(max_length=80, blank=True)
    currency = models.ForeignKey(Currency, null=True, blank=True, on_delete=models.SET_NULL)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "countries"

    def __str__(self):
        return self.name


class Region(models.Model):
    """A sales or administrative region inside a country (e.g. a governorate)."""

    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="regions")
    name = models.CharField(max_length=80)
    name_ar = models.CharField(max_length=80, blank=True)
    aliases = models.CharField(max_length=255, blank=True,
                               help_text='Other spellings found in imports, separated by "|"')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["country__name", "name"]
        unique_together = [("country", "name")]

    def __str__(self):
        return self.name


class UomCategory(models.Model):
    """Units can only be converted inside one category (e.g. Volume)."""

    name = models.CharField(max_length=40, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "unit of measure category"
        verbose_name_plural = "unit of measure categories"

    def __str__(self):
        return self.name


class Uom(models.Model):
    REFERENCE, BIGGER, SMALLER = "reference", "bigger", "smaller"
    TYPES = [(REFERENCE, "Reference unit"), (BIGGER, "Bigger than the reference"),
             (SMALLER, "Smaller than the reference")]

    category = models.ForeignKey(UomCategory, on_delete=models.PROTECT, related_name="units")
    name = models.CharField(max_length=40)
    uom_type = models.CharField(max_length=10, choices=TYPES, default=REFERENCE)
    ratio = models.DecimalField(
        max_digits=16, decimal_places=6, default=1,
        help_text="How many reference units in one of this unit (bigger), or how many of "
                  "this unit in one reference unit (smaller).")
    rounding = models.DecimalField(max_digits=10, decimal_places=6, default=Decimal("0.01"))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["category__name", "name"]
        unique_together = [("category", "name")]
        verbose_name = "unit of measure"

    def __str__(self):
        return self.name

    def clean(self):
        if self.ratio is None or self.ratio <= 0:
            raise ValidationError({"ratio": "The ratio must be greater than zero."})

    @property
    def factor(self):
        """Reference units in one of this unit."""
        if self.uom_type == self.BIGGER:
            return Decimal(self.ratio)
        if self.uom_type == self.SMALLER:
            return Decimal(1) / Decimal(self.ratio)
        return Decimal(1)

    def convert(self, quantity, to_uom):
        if to_uom.category_id != self.category_id:
            raise ValidationError(f"Cannot convert {self} to {to_uom}: different categories.")
        return Decimal(quantity) * self.factor / to_uom.factor


class Species(models.Model):
    """Target animal species (used by products and customer profiles)."""

    POULTRY, RUMINANT, SWINE, EQUINE, COMPANION, AQUA, OTHER = (
        "poultry", "ruminant", "swine", "equine", "companion", "aquaculture", "other")
    GROUPS = [(POULTRY, "Poultry"), (RUMINANT, "Ruminants"), (SWINE, "Swine"),
              (EQUINE, "Equine"), (COMPANION, "Companion animals"),
              (AQUA, "Aquaculture"), (OTHER, "Other")]

    name = models.CharField(max_length=60, unique=True)
    name_ar = models.CharField(max_length=60, blank=True)
    group = models.CharField(max_length=12, choices=GROUPS, default=OTHER)
    is_food_producing = models.BooleanField(
        default=True, help_text="Withdrawal periods apply to food-producing species.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["group", "name"]
        verbose_name_plural = "species"

    def __str__(self):
        return self.name


class RegulatoryAuthority(models.Model):
    """A body that registers products or licenses traders (e.g. EDA, GOVS)."""

    country = models.ForeignKey(Country, on_delete=models.PROTECT, related_name="authorities")
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=160)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["country__name", "code"]
        unique_together = [("country", "code")]
        verbose_name_plural = "regulatory authorities"

    def __str__(self):
        return f"{self.code} ({self.country.code})"


# ---------------------------------------------------------------------------
# Companies, users and roles
# ---------------------------------------------------------------------------
class Company(models.Model):
    name = models.CharField(max_length=160, unique=True)
    legal_name = models.CharField(max_length=200, blank=True)
    country = models.ForeignKey(Country, on_delete=models.PROTECT)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT,
                                 help_text="Company (accounting) currency")
    tax_id = models.CharField("Tax ID", max_length=40, blank=True)
    commercial_register_no = models.CharField(max_length=40, blank=True)
    address = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    logo = models.FileField(upload_to="companies/", blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self):
        return self.name


class CompanyOwnedQuerySet(models.QuerySet):
    def for_company(self, company):
        return self.filter(company=company)


class CompanyOwned(models.Model):
    """Base for records that belong to one company. Views must filter with
    ``Model.objects.for_company(request.company)``."""

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")

    objects = CompanyOwnedQuerySet.as_manager()

    class Meta:
        abstract = True


class Role(models.Model):
    """A job role. Roles are declared in code with ``registry.register_role``
    and synced to this table; screens check them with ``role_required``."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=255, blank=True)
    order = models.PositiveSmallIntegerField(default=100)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, username=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    email = models.EmailField(unique=True)
    roles = models.ManyToManyField(Role, blank=True, related_name="users")
    companies = models.ManyToManyField(Company, blank=True, related_name="users",
                                       help_text="Companies this user may work in")
    default_company = models.ForeignKey(Company, null=True, blank=True,
                                        on_delete=models.SET_NULL, related_name="+")
    phone = models.CharField(max_length=40, blank=True)
    job_title = models.CharField(max_length=80, blank=True)
    language = models.CharField(max_length=5, choices=settings.LANGUAGES, default="en")
    regions = models.ManyToManyField(Region, blank=True, related_name="+",
                                     help_text="Territory, for sales and field roles")
    failed_login_attempts = models.PositiveSmallIntegerField(default=0)
    is_locked = models.BooleanField(default=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        ordering = ["first_name", "last_name"]

    def __str__(self):
        return self.get_full_name() or self.email

    def role_codes(self):
        if not hasattr(self, "_role_codes"):
            self._role_codes = set(self.roles.values_list("code", flat=True)) \
                if self.pk else set()
        return self._role_codes

    def has_role(self, *codes):
        """True if the user holds any of ``codes``. Superusers hold every role."""
        if self.is_superuser:
            return True
        return bool(self.role_codes() & set(codes))

    @property
    def role_labels(self):
        if self.is_superuser and not self.pk:
            return ["Superuser"]
        return [r.name for r in self.roles.all()] or (["Superuser"] if self.is_superuser else [])

    def allowed_companies(self):
        if self.is_superuser:
            return Company.objects.filter(is_active=True)
        return self.companies.filter(is_active=True)


class LoginCode(models.Model):
    """One-time code for two-factor login."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    code = models.CharField(max_length=6)
    created_at = models.DateTimeField(default=timezone.now)
    used = models.BooleanField(default=False)

    def is_valid(self, minutes=10):
        return not self.used and timezone.now() - self.created_at < timedelta(minutes=minutes)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
class BusinessRule(models.Model):
    """A configurable threshold, per company. Declared in code with
    ``registry.register_rule``; read with ``core.rules.rule``."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="rules")
    key = models.SlugField(max_length=60)
    value = models.DecimalField(max_digits=16, decimal_places=4)
    changed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["key"]
        unique_together = [("company", "key")]

    def __str__(self):
        return f"{self.key} = {self.value}"

    @property
    def spec(self):
        from .registry import RULES
        return RULES.get(self.key)


class ReasonCode(models.Model):
    """Configurable reason codes for dropdowns (adjustments, write-offs, lost
    deals...). ``kind`` is a free code each app chooses."""

    kind = models.SlugField(max_length=40)
    code = models.SlugField(max_length=40)
    label = models.CharField(max_length=120)
    label_ar = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["kind", "label"]
        unique_together = [("kind", "code")]

    def __str__(self):
        return self.label


class Sequence(CompanyOwned):
    """Document numbering per company: ``prefix`` may contain ``{year}``."""

    code = models.SlugField(max_length=40)
    prefix = models.CharField(max_length=30, blank=True)
    padding = models.PositiveSmallIntegerField(default=5)
    next_number = models.PositiveIntegerField(default=1)
    reset_yearly = models.BooleanField(default=True)
    last_year = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        unique_together = [("company", "code")]

    def __str__(self):
        return f"{self.company} / {self.code}"

    @classmethod
    def next(cls, company, code, prefix=None, padding=5):
        """Return the next number, e.g. ``SO/2026/00001``. Safe under
        concurrency (row lock)."""
        year = timezone.localdate().year
        with transaction.atomic():
            seq, _ = cls.objects.select_for_update().get_or_create(
                company=company, code=code,
                defaults={"prefix": prefix if prefix is not None else code.upper() + "/{year}/",
                          "padding": padding, "last_year": year})
            if seq.reset_yearly and seq.last_year != year:
                seq.next_number = 1
                seq.last_year = year
            number = seq.next_number
            seq.next_number += 1
            seq.save(update_fields=["next_number", "last_year"])
        return seq.prefix.format(year=year) + str(number).zfill(seq.padding)


class ExchangeRate(models.Model):
    """``rate``: value of one unit of ``currency`` in the company currency on
    ``date`` (e.g. 1 USD = 48.50 EGP)."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="rates")
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT)
    date = models.DateField(default=timezone.localdate)
    rate = models.DecimalField(max_digits=18, decimal_places=8)

    class Meta:
        ordering = ["-date"]
        unique_together = [("company", "currency", "date")]

    def __str__(self):
        return f"1 {self.currency} = {self.rate} {self.company.currency} ({self.date})"


# ---------------------------------------------------------------------------
# Audit trail, notifications and reminders
# ---------------------------------------------------------------------------
class AuditLog(models.Model):
    """Append-only audit trail: entries can be neither edited nor deleted."""

    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="+")
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                             related_name="+")
    action = models.SlugField(max_length=30, help_text="e.g. login, create, update, approve")
    description = models.CharField(max_length=255)
    record_ref = models.CharField(max_length=80, blank=True)
    old_value = models.TextField(blank=True)
    new_value = models.TextField(blank=True)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-timestamp", "-id"]

    def __str__(self):
        return f"{self.timestamp:%Y-%m-%d %H:%M} {self.action} {self.record_ref}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionDenied("Audit log entries cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Audit log entries cannot be deleted.")


class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    message = models.CharField(max_length=255)
    link = models.CharField(max_length=255, blank=True)
    level = models.CharField(max_length=10, default="info")
    created_at = models.DateTimeField(default=timezone.now)
    is_read = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.message


class Reminder(models.Model):
    """A data-based reminder of recurring work that is due. Opened, refreshed
    and resolved by ``core.reminders.generate`` from the registered
    generators. Explains itself in four parts: what the data shows, the
    impact, the recommendation and what it is based on."""

    HIGH, MEDIUM, LOW = "high", "medium", "low"
    PRIORITIES = [(HIGH, "High"), (MEDIUM, "Medium"), (LOW, "Low")]
    OPEN, SNOOZED, DONE, RESOLVED = "open", "snoozed", "done", "resolved"
    STATUSES = [(OPEN, "Open"), (SNOOZED, "Snoozed"), (DONE, "Done"),
                (RESOLVED, "Resolved by the system")]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="+")
    key = models.CharField(max_length=160)
    kind = models.SlugField(max_length=40)
    roles = models.JSONField(default=list)
    users = models.JSONField(default=list, blank=True,
                             help_text="Ids of individual users who also see it")
    title = models.CharField(max_length=200)
    explain = models.TextField(help_text="What the data shows")
    impact = models.TextField(help_text="Impact on the company and its KPIs")
    recommendation = models.TextField()
    basis = models.TextField(help_text="What the recommendation is based on")
    url = models.CharField(max_length=255, blank=True)
    action_label = models.CharField(max_length=60, blank=True)
    priority = models.CharField(max_length=6, choices=PRIORITIES, default=MEDIUM)
    status = models.CharField(max_length=10, choices=STATUSES, default=OPEN, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    snoozed_until = models.DateField(null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="+")

    class Meta:
        ordering = ["status", "-updated_at"]
        unique_together = [("company", "key")]

    def __str__(self):
        return self.title

    def visible_to(self, user):
        """Holders of ``roles``, the individual ``users``, and superusers."""
        return user.is_superuser or user.pk in (self.users or []) or \
            user.has_role(*self.roles)


class RecentItem(CompanyOwned):
    """A record the user opened lately; the last ten per user and company
    show in the command palette and on the home page."""

    KEEP = 10

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    url = models.CharField(max_length=255)
    label = models.CharField(max_length=160)
    module = models.CharField(max_length=60, blank=True, help_text="Menu module title")
    icon = models.CharField(max_length=40, blank=True)
    viewed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-viewed_at", "-id"]
        unique_together = [("company", "user", "url")]

    def __str__(self):
        return self.label
