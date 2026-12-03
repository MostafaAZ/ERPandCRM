"""Contacts: the customers, vendors and people a company deals with.

One ``Partner`` table holds companies and the people who work for them, like
an address book. A partner can be a customer, a vendor or both. Animal-health
fields: the kind of business (vet clinic, farm, feed mill...), the species it
serves, its herd or flock size, whether it can store cold-chain products, and
the trading licences it holds.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import CompanyOwned, Country, Region, RegulatoryAuthority, Species


class PartnerType(models.Model):
    """Kind of business, e.g. veterinary clinic, poultry farm, distributor."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    name_ar = models.CharField(max_length=80, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class PartnerTag(models.Model):
    name = models.CharField(max_length=60, unique=True)
    color = models.CharField(max_length=20, default="secondary",
                             help_text="Bootstrap colour name, e.g. primary, success")

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class LicenceType(models.Model):
    """A kind of licence or document a partner may need, e.g. a veterinary
    trading licence or a commercial register. ``required_to_buy`` marks the
    licences a customer must hold before it can buy regulated products."""

    name = models.CharField(max_length=100, unique=True)
    authority = models.ForeignKey(RegulatoryAuthority, null=True, blank=True,
                                  on_delete=models.SET_NULL)
    required_to_buy = models.BooleanField(
        default=False, help_text="Customers need a valid licence of this type to buy "
                                 "regulated (registered) products.")
    has_expiry = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Partner(CompanyOwned):
    CONTACT, INVOICE, DELIVERY, OTHER = "contact", "invoice", "delivery", "other"
    ADDRESS_TYPES = [(CONTACT, "Contact"), (INVOICE, "Invoice address"),
                     (DELIVERY, "Delivery address"), (OTHER, "Other address")]

    is_company = models.BooleanField(default=True,
                                     help_text="A company (not a person)")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE,
                               related_name="children",
                               help_text="The company this person or address belongs to")
    address_type = models.CharField(max_length=10, choices=ADDRESS_TYPES, default=CONTACT)
    name = models.CharField(max_length=160)
    name_ar = models.CharField("Arabic name", max_length=160, blank=True)
    ref = models.CharField("Reference", max_length=40, blank=True, db_index=True,
                           help_text="Internal or legacy code (e.g. from an import)")
    job_title = models.CharField(max_length=80, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    mobile = models.CharField(max_length=40, blank=True)
    website = models.URLField(blank=True)
    street = models.CharField(max_length=200, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL)
    country = models.ForeignKey(Country, null=True, blank=True, on_delete=models.SET_NULL)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    tax_id = models.CharField("Tax ID", max_length=40, blank=True)
    commercial_register_no = models.CharField(max_length=40, blank=True, db_index=True)

    is_customer = models.BooleanField(default=False)
    is_vendor = models.BooleanField(default=False)
    partner_type = models.ForeignKey(PartnerType, null=True, blank=True,
                                     on_delete=models.SET_NULL, verbose_name="business type")
    tags = models.ManyToManyField(PartnerTag, blank=True)
    salesperson = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")

    # Animal-health profile
    species = models.ManyToManyField(Species, blank=True, help_text="Species served or raised")
    herd_size = models.PositiveIntegerField("Herd / flock size", null=True, blank=True)
    cold_chain_capable = models.BooleanField(
        default=False, help_text="Can receive and store refrigerated or frozen products")

    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name"]
        indexes = [models.Index(fields=["company", "name"])]

    def __str__(self):
        if self.parent_id and not self.is_company:
            return f"{self.parent.name}, {self.name}"
        return self.name

    @property
    def commercial_partner(self):
        """The company at the top of the tree (licences and terms live there)."""
        p = self
        while p.parent_id:
            p = p.parent
        return p

    def address_of(self, kind):
        """The child address of a type (invoice, delivery), else self."""
        child = self.children.filter(address_type=kind, is_active=True).first()
        return child or self

    def valid_licences(self, on_date=None):
        on_date = on_date or timezone.localdate()
        return self.commercial_partner.licences.filter(
            status=PartnerLicence.VERIFIED).filter(
            models.Q(expiry_date__isnull=True) | models.Q(expiry_date__gte=on_date))

    def missing_licences_to_buy(self, on_date=None):
        """Licence types required to buy regulated products that this partner
        does not hold as verified and in date."""
        held = set(self.valid_licences(on_date).values_list("licence_type_id", flat=True))
        return [t for t in LicenceType.objects.filter(required_to_buy=True, is_active=True)
                if t.pk not in held]

    def can_buy_regulated(self, on_date=None):
        return not self.missing_licences_to_buy(on_date)


class PartnerLicence(models.Model):
    PENDING, VERIFIED, REJECTED = "pending", "verified", "rejected"
    STATUSES = [(PENDING, "Pending verification"), (VERIFIED, "Verified"),
                (REJECTED, "Rejected")]

    partner = models.ForeignKey(Partner, on_delete=models.CASCADE, related_name="licences")
    licence_type = models.ForeignKey(LicenceType, on_delete=models.PROTECT)
    number = models.CharField(max_length=60)
    issue_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    document = models.FileField(upload_to="licences/", blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=PENDING)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")
    verified_at = models.DateTimeField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["expiry_date"]

    def __str__(self):
        return f"{self.licence_type} {self.number}"

    def is_valid(self, on_date=None):
        on_date = on_date or timezone.localdate()
        return self.status == self.VERIFIED and (
            self.expiry_date is None or self.expiry_date >= on_date)

    @property
    def days_to_expiry(self):
        if self.expiry_date is None:
            return None
        return (self.expiry_date - timezone.localdate()).days
