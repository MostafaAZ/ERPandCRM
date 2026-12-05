"""CRM: accounts, leads and opportunities, activities, sales teams,
campaigns.

Every record belongs to a company (``CompanyOwned``). Customers themselves are
``contacts.Partner`` records; the CRM adds a profile on top of them
(``AccountProfile``) instead of changing the foundation.
"""
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.models import CompanyOwned, ReasonCode, Region, Species

USER = settings.AUTH_USER_MODEL


# ---------------------------------------------------------------------------
# Product lines, sales teams, stages, targets
# ---------------------------------------------------------------------------
class ProductLine(CompanyOwned):
    """A group of product categories sold by its own reps, e.g. "Vaccines and
    medicaments" or "Feed additives"."""

    name = models.CharField(max_length=80)
    code = models.SlugField(max_length=30)
    categories = models.ManyToManyField("products.ProductCategory", blank=True,
                                        related_name="+",
                                        help_text="Product categories in this line "
                                                  "(sub-categories are included).")
    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        unique_together = [("company", "code")]

    def __str__(self):
        return self.name

    def category_ids(self):
        """Ids of the line's categories and all their sub-categories."""
        from products.models import ProductCategory

        ids = set(self.categories.values_list("pk", flat=True))
        frontier = set(ids)
        while frontier:
            frontier = set(ProductCategory.objects.filter(parent_id__in=frontier)
                           .values_list("pk", flat=True)) - ids
            ids |= frontier
        return ids

    def includes(self, product):
        return product.category_id in self.category_ids()


class SalesTeam(CompanyOwned):
    name = models.CharField(max_length=80)
    product_line = models.ForeignKey(ProductLine, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="teams")
    regions = models.ManyToManyField(Region, blank=True, related_name="+",
                                     help_text="Territory. Empty: all regions.")
    leader = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="+")
    uses_leads = models.BooleanField(
        default=True, help_text="New enquiries start as leads to qualify. Off: they "
                                "start as opportunities in the pipeline.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("crm:team_detail", args=[self.pk])

    def stages(self):
        return Stage.for_team(self)

    def active_members(self):
        return self.members.filter(is_active=True, user__is_active=True).select_related("user")


class TeamMember(models.Model):
    team = models.ForeignKey(SalesTeam, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="crm_memberships")
    regions = models.ManyToManyField(Region, blank=True, related_name="+",
                                     help_text="The member's own territory inside the "
                                               "team. Empty: the team's territory.")
    auto_assign = models.BooleanField("Receives automatic assignments", default=True)
    max_open = models.PositiveIntegerField(
        "Maximum open leads", default=0,
        help_text="Automatic assignment skips the member above this. 0: no limit.")
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = [("team", "user")]
        ordering = ["team", "user__first_name"]

    def __str__(self):
        return f"{self.user} ({self.team})"

    def covers(self, region):
        if region is None:
            return True
        own = set(self.regions.values_list("pk", flat=True))
        if own:
            return region.pk in own
        team = set(self.team.regions.values_list("pk", flat=True))
        return not team or region.pk in team


class Stage(CompanyOwned):
    """A pipeline stage. ``team`` empty: shared by every team without stages
    of its own."""

    team = models.ForeignKey(SalesTeam, null=True, blank=True, on_delete=models.CASCADE,
                             related_name="own_stages")
    name = models.CharField(max_length=60)
    sequence = models.PositiveSmallIntegerField(default=10)
    probability = models.PositiveSmallIntegerField(
        default=10, help_text="Default probability of winning (%) at this stage.")
    is_won = models.BooleanField("Won stage", default=False)
    folded = models.BooleanField("Folded in the pipeline", default=False)
    requirements = models.CharField(max_length=255, blank=True,
                                    help_text="What must be true to reach this stage.")

    class Meta:
        ordering = ["sequence", "pk"]

    def __str__(self):
        return self.name

    def clean(self):
        if self.probability > 100:
            raise ValidationError({"probability": "At most 100%."})

    @classmethod
    def for_team(cls, team, company=None):
        company = company or team.company
        qs = cls.objects.filter(company=company)
        if team is not None and qs.filter(team=team).exists():
            return qs.filter(team=team)
        return qs.filter(team__isnull=True)


class SalesTarget(CompanyOwned):
    """Monthly target for a team or one of its reps."""

    team = models.ForeignKey(SalesTeam, on_delete=models.CASCADE, related_name="targets")
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.CASCADE,
                             related_name="+", help_text="Empty: the whole team.")
    month = models.DateField(help_text="First day of the month")
    revenue = models.DecimalField("Won revenue target", max_digits=14, decimal_places=2,
                                  default=0)
    won_deals = models.PositiveIntegerField(default=0)
    visits = models.PositiveIntegerField("Field visits", default=0)

    class Meta:
        ordering = ["-month", "team", "user"]
        unique_together = [("team", "user", "month")]

    def __str__(self):
        who = self.user or self.team
        return f"{who} {self.month:%b %Y}"

    def save(self, *a, **kw):
        self.month = self.month.replace(day=1)
        super().save(*a, **kw)


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
class AccountProfile(CompanyOwned):
    """The CRM view of a customer or prospect (a company ``Partner``).
    Business type, species, herd size, region and licences stay on the
    partner."""

    PROSPECT, ACTIVE, LAPSED, LOST = "prospect", "active", "lapsed", "lost"
    STATUSES = [(PROSPECT, "Prospect"), (ACTIVE, "Active customer"),
                (LAPSED, "Lapsed customer"), (LOST, "Lost customer")]
    TIERS = [("A", "A – key account"), ("B", "B – regular"), ("C", "C – occasional")]

    partner = models.OneToOneField("contacts.Partner", on_delete=models.CASCADE,
                                   related_name="crm_profile")
    status = models.CharField(max_length=10, choices=STATUSES, default=PROSPECT)
    tier = models.CharField(max_length=1, choices=TIERS, default="B")
    potential = models.DecimalField("Yearly potential", max_digits=14, decimal_places=2,
                                    default=0, help_text="Estimated yearly purchases of "
                                                         "our product lines")
    sites = models.PositiveIntegerField("Sites / houses", null=True, blank=True)
    visit_interval_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Visit at least this often. Empty: the business "
                                         "rule for field visits.")
    competitors = models.CharField(max_length=255, blank=True,
                                   help_text="Suppliers and brands they buy today")
    notes = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["partner__name"]

    def __str__(self):
        return str(self.partner)

    def get_absolute_url(self):
        return reverse("crm:account_detail", args=[self.partner_id])


class AccountRep(models.Model):
    """The rep in charge of an account for one product line."""

    account = models.ForeignKey(AccountProfile, on_delete=models.CASCADE, related_name="reps")
    product_line = models.ForeignKey(ProductLine, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="+")

    class Meta:
        unique_together = [("account", "product_line")]

    def __str__(self):
        return f"{self.user} – {self.product_line}"


class KeyPerson(models.Model):
    """A key veterinarian or decision maker at an account (a person under the
    partner)."""

    ROLES = [("vet", "Veterinarian"), ("owner", "Owner / general manager"),
             ("purchaser", "Purchasing"), ("technical", "Technical / production manager"),
             ("finance", "Finance"), ("influencer", "Influencer / consultant"),
             ("other", "Other")]
    INFLUENCE = [("decides", "Decides"), ("influences", "Influences"), ("uses", "Uses"),
                 ("informed", "Kept informed")]

    account = models.ForeignKey(AccountProfile, on_delete=models.CASCADE, related_name="people")
    person = models.ForeignKey("contacts.Partner", on_delete=models.CASCADE, related_name="+")
    role = models.CharField(max_length=12, choices=ROLES, default="vet")
    influence = models.CharField(max_length=12, choices=INFLUENCE, default="influences")
    is_primary = models.BooleanField("Main contact", default=False)
    notes = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-is_primary", "person__name"]
        unique_together = [("account", "person")]

    def __str__(self):
        return f"{self.person.name} ({self.get_role_display()})"


# ---------------------------------------------------------------------------
# Leads and opportunities
# ---------------------------------------------------------------------------
class LeadQuerySet(models.QuerySet):
    def for_company(self, company):
        return self.filter(company=company)

    def open(self):
        return self.filter(active=True, won_at__isnull=True)

    def leads(self):
        return self.filter(kind=Lead.LEAD)

    def opportunities(self):
        return self.filter(kind=Lead.OPPORTUNITY)


class Lead(CompanyOwned):
    """An enquiry (lead) or a qualified deal in the pipeline (opportunity)."""

    LEAD, OPPORTUNITY = "lead", "opportunity"
    KINDS = [(LEAD, "Lead"), (OPPORTUNITY, "Opportunity")]
    SOURCES = [("visit", "Field visit"), ("phone", "Phone call"), ("referral", "Referral"),
               ("exhibition", "Exhibition / conference"), ("campaign", "Campaign"),
               ("tender", "Tender"), ("existing", "Existing customer"), ("import", "Import"),
               ("other", "Other")]
    PRIORITIES = [(0, "Normal"), (1, "Good"), (2, "Very good"), (3, "Excellent")]

    number = models.CharField(max_length=30, db_index=True, blank=True)
    kind = models.CharField(max_length=12, choices=KINDS, default=LEAD)
    name = models.CharField("Title", max_length=160)
    partner = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="crm_leads",
                                verbose_name="customer")
    # Prospect details while there is no partner yet
    company_name = models.CharField(max_length=160, blank=True)
    contact_name = models.CharField(max_length=120, blank=True)
    job_title = models.CharField(max_length=80, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    city = models.CharField(max_length=80, blank=True)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="+")
    account_type = models.ForeignKey("contacts.PartnerType", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+",
                                     verbose_name="business type")
    species = models.ManyToManyField(Species, blank=True, related_name="+")
    herd_size = models.PositiveIntegerField("Herd / flock size", null=True, blank=True)

    product_line = models.ForeignKey(ProductLine, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    team = models.ForeignKey(SalesTeam, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="leads", verbose_name="sales team")
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="crm_leads", verbose_name="salesperson")
    stage = models.ForeignKey(Stage, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="leads")
    expected_revenue = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    probability = models.PositiveSmallIntegerField(default=10)
    probability_manual = models.BooleanField(default=False)
    expected_close = models.DateField(null=True, blank=True)
    priority = models.PositiveSmallIntegerField(choices=PRIORITIES, default=0)
    source = models.CharField(max_length=12, choices=SOURCES, default="other")
    campaign = models.ForeignKey("Campaign", null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="leads")
    description = models.TextField(blank=True)

    score = models.PositiveSmallIntegerField(default=0)
    score_detail = models.JSONField(default=list, blank=True)

    active = models.BooleanField(default=True)
    lost_reason = models.ForeignKey(ReasonCode, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+",
                                    limit_choices_to={"kind": "lost-reason"})
    lost_note = models.CharField(max_length=255, blank=True)
    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="merged_from")

    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    converted_at = models.DateTimeField(null=True, blank=True)
    stage_changed_at = models.DateTimeField(null=True, blank=True)
    won_at = models.DateTimeField(null=True, blank=True)
    lost_at = models.DateTimeField(null=True, blank=True)

    objects = LeadQuerySet.as_manager()

    class Meta:
        ordering = ["-priority", "-created_at"]
        indexes = [models.Index(fields=["company", "kind", "active"])]

    def __str__(self):
        return f"{self.number} {self.name}".strip()

    def get_absolute_url(self):
        return reverse("crm:lead_detail", args=[self.pk])

    @property
    def is_won(self):
        return self.won_at is not None

    @property
    def is_lost(self):
        return not self.active and self.merged_into_id is None

    @property
    def status(self):
        if self.merged_into_id:
            return "merged"
        if self.is_won:
            return "won"
        if not self.active:
            return "lost"
        return "open"

    @property
    def weighted_revenue(self):
        return (self.expected_revenue * Decimal(self.probability) / 100).quantize(Decimal("0.01"))

    @property
    def display_company(self):
        return self.partner.commercial_partner.name if self.partner_id else self.company_name

    def is_overdue_close(self):
        return (self.status == "open" and self.expected_close is not None
                and self.expected_close < timezone.localdate())


class LeadProduct(models.Model):
    """A product the customer is interested in."""

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="products")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(max_digits=14, decimal_places=3, default=1)
    price_unit = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True,
                                     help_text="Empty: the product's sales price")
    note = models.CharField(max_length=160, blank=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return f"{self.product} × {self.quantity}"

    @property
    def unit_price(self):
        return self.price_unit if self.price_unit is not None else self.product.list_price

    @property
    def subtotal(self):
        return (self.unit_price * self.quantity).quantize(Decimal("0.01"))


class AssignmentRule(CompanyOwned):
    """Routes new, unassigned leads to a team and rep. The first matching
    active rule in sequence wins. Empty criteria match everything."""

    name = models.CharField(max_length=80)
    sequence = models.PositiveSmallIntegerField(default=10)
    regions = models.ManyToManyField(Region, blank=True, related_name="+")
    product_line = models.ForeignKey(ProductLine, null=True, blank=True,
                                     on_delete=models.CASCADE, related_name="+")
    account_types = models.ManyToManyField("contacts.PartnerType", blank=True,
                                           related_name="+", verbose_name="business types")
    min_score = models.PositiveSmallIntegerField(default=0)
    team = models.ForeignKey(SalesTeam, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+",
                             help_text="Empty: the team member with the fewest open leads "
                                       "who covers the region.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sequence", "pk"]

    def __str__(self):
        return self.name


class ScoringRule(CompanyOwned):
    """Adds points to a lead's score when its data matches."""

    CRITERIA = [
        ("account_type", "Business type is"),
        ("region", "Region is"),
        ("species", "Serves species"),
        ("herd_min", "Herd / flock size at least"),
        ("product_line", "Product line is"),
        ("source", "Source is"),
        ("has_email", "Has an email address"),
        ("has_phone", "Has a phone number"),
        ("has_products", "Has products of interest"),
        ("revenue_min", "Expected revenue at least"),
        ("existing_customer", "Is an existing customer"),
        ("campaign", "Came from a campaign"),
    ]
    VALUE_NEEDED = {"account_type", "region", "species", "herd_min", "product_line", "source",
                    "revenue_min"}

    name = models.CharField(max_length=80, blank=True)
    criterion = models.CharField(max_length=20, choices=CRITERIA)
    value = models.CharField(max_length=80, blank=True,
                             help_text="Code or name (type, region, species, line, source) "
                                       "or a number (minimums). Not needed for yes/no "
                                       "criteria.")
    points = models.SmallIntegerField(default=10)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["criterion", "pk"]

    def __str__(self):
        return self.name or f"{self.get_criterion_display()} {self.value}".strip()

    def clean(self):
        if self.criterion in self.VALUE_NEEDED and not self.value:
            raise ValidationError({"value": "This criterion needs a value."})
        if self.criterion in ("herd_min", "revenue_min"):
            try:
                Decimal(self.value)
            except Exception:
                raise ValidationError({"value": "Enter a number."})


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------
class ActivityType(CompanyOwned):
    CALL, MEETING, VISIT, TASK, EMAIL, OFFER = "call", "meeting", "visit", "task", "email", "offer"
    CATEGORIES = [(CALL, "Phone call"), (MEETING, "Meeting"), (VISIT, "Field visit"),
                  (TASK, "To-do"), (EMAIL, "Email (logged)"),
                  (OFFER, "Near-expiry offer")]
    ICONS = {CALL: "bi-telephone", MEETING: "bi-people", VISIT: "bi-geo-alt",
             TASK: "bi-check2-square", EMAIL: "bi-envelope", OFFER: "bi-hourglass-split"}

    name = models.CharField(max_length=60)
    category = models.CharField(max_length=10, choices=CATEGORIES, default=TASK)
    default_days = models.PositiveSmallIntegerField(
        "Due after (days)", default=0, help_text="Default due date: today plus this.")
    default_summary = models.CharField(max_length=120, blank=True)
    next_type = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+", verbose_name="suggested follow-up",
                                  help_text="Proposed when an activity of this type is done.")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def icon(self):
        return self.ICONS.get(self.category, "bi-check2-square")


class VisitRoute(CompanyOwned):
    """A rep's field visits for one day, in route order."""

    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="+")
    date = models.DateField()
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="+")
    start_point = models.CharField(max_length=160, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-date"]
        unique_together = [("company", "user", "date")]

    def __str__(self):
        return f"{self.user} – {self.date:%a %d %b %Y}"

    def get_absolute_url(self):
        return reverse("crm:route_detail", args=[self.pk])


class Activity(CompanyOwned):
    PENDING, ACCEPTED, DECLINED = "pending", "accepted", "declined"
    OFFER_OUTCOMES = [(PENDING, "Waiting for an answer"), (ACCEPTED, "Accepted"),
                      (DECLINED, "Declined")]

    activity_type = models.ForeignKey(ActivityType, on_delete=models.PROTECT, related_name="+")
    summary = models.CharField(max_length=160)
    note = models.TextField(blank=True)
    due_date = models.DateField(default=timezone.localdate)
    due_time = models.TimeField(null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="crm_activities",
                             verbose_name="assigned to")
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.CASCADE,
                             related_name="activities")
    partner = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                on_delete=models.CASCADE, related_name="crm_activities",
                                verbose_name="account")
    campaign = models.ForeignKey("Campaign", null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="activities")
    route = models.ForeignKey(VisitRoute, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="stops")
    route_order = models.PositiveSmallIntegerField(default=0)

    done = models.BooleanField(default=False)
    done_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField("Outcome / visit report", blank=True)
    products_presented = models.ManyToManyField("products.Product", blank=True,
                                                related_name="+")
    # Field visits: check-in on arrival (time, and the phone's position when allowed).
    checked_in_at = models.DateTimeField(null=True, blank=True)
    checkin_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    checkin_lon = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    # Near-expiry offer: a specific lot offered before it is written off.
    product = models.ForeignKey("products.Product", null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="+",
                                verbose_name="offered product")
    lot_ref = models.CharField("Lot number", max_length=60, blank=True)
    lot_id = models.PositiveIntegerField(
        null=True, blank=True, help_text="Id of the ERP lot (inventory). Becomes a link "
                                         "to the lot once the ERP is merged.")
    lot_expiry = models.DateField(null=True, blank=True)
    offered_qty = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    offer_price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    offer_outcome = models.CharField(max_length=10, choices=OFFER_OUTCOMES, blank=True)

    created_by = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["done", "due_date", "due_time", "pk"]
        verbose_name_plural = "activities"
        indexes = [models.Index(fields=["company", "user", "done", "due_date"])]

    def __str__(self):
        return f"{self.activity_type}: {self.summary}"

    def get_absolute_url(self):
        return reverse("crm:activity_edit", args=[self.pk])

    def clean(self):
        if self.activity_type_id and self.activity_type.category == ActivityType.OFFER:
            errors = {}
            if not self.partner_id and not (self.lead_id and self.lead.partner_id):
                errors["partner"] = "A near-expiry offer is made to an existing customer."
            if not self.product_id:
                errors["product"] = "Choose the product offered."
            if errors:
                raise ValidationError(errors)

    @property
    def is_overdue(self):
        return not self.done and self.due_date < timezone.localdate()

    @property
    def state(self):
        if self.done:
            return "done"
        today = timezone.localdate()
        if self.due_date < today:
            return "overdue"
        return "today" if self.due_date == today else "planned"

    @property
    def account(self):
        if self.partner_id:
            return self.partner
        if self.lead_id and self.lead.partner_id:
            return self.lead.partner
        return None

    @property
    def is_visit(self):
        return self.activity_type.category == ActivityType.VISIT

    @property
    def is_offer(self):
        return self.activity_type.category == ActivityType.OFFER


class ActivitySample(models.Model):
    """A free sample left during a visit."""

    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="samples")
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=1)
    lot_ref = models.CharField("Lot", max_length=60, blank=True)

    def __str__(self):
        return f"{self.product} × {self.quantity}"


class ActivityPlan(CompanyOwned):
    """A reusable series of activities, e.g. "New poultry farm onboarding"."""

    LEAD, ACCOUNT = "lead", "account"
    name = models.CharField(max_length=80)
    applies_to = models.CharField(max_length=10, choices=[(LEAD, "Leads and opportunities"),
                                                          (ACCOUNT, "Accounts")], default=LEAD)
    description = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ActivityPlanStep(models.Model):
    OWNER, LEADER, SPECIFIC = "owner", "leader", "user"
    ASSIGN = [(OWNER, "The record's salesperson"), (LEADER, "The team leader"),
              (SPECIFIC, "A specific user")]

    plan = models.ForeignKey(ActivityPlan, on_delete=models.CASCADE, related_name="steps")
    activity_type = models.ForeignKey(ActivityType, on_delete=models.PROTECT, related_name="+")
    summary = models.CharField(max_length=160)
    days_after = models.PositiveSmallIntegerField("Due after (days)", default=0)
    assign_to = models.CharField(max_length=6, choices=ASSIGN, default=OWNER)
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")

    class Meta:
        ordering = ["days_after", "pk"]

    def __str__(self):
        return f"+{self.days_after}d {self.summary}"


# ---------------------------------------------------------------------------
# Segments and campaigns
# ---------------------------------------------------------------------------
class Segment(CompanyOwned):
    """Saved criteria that select accounts. Empty criteria match all."""

    name = models.CharField(max_length=80)
    account_types = models.ManyToManyField("contacts.PartnerType", blank=True,
                                           related_name="+", verbose_name="business types")
    species = models.ManyToManyField(Species, blank=True, related_name="+")
    regions = models.ManyToManyField(Region, blank=True, related_name="+")
    min_herd_size = models.PositiveIntegerField(null=True, blank=True)
    statuses = models.CharField(
        "Account statuses", max_length=60, blank=True,
        help_text="Comma-separated: prospect, active, lapsed, lost. Empty: all.")
    tiers = models.CharField(max_length=10, blank=True, help_text="e.g. A,B. Empty: all.")
    rep = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                            related_name="+", verbose_name="account rep")
    customers_only = models.BooleanField(default=False)
    cold_chain_only = models.BooleanField(
        default=False, help_text="Only accounts able to store refrigerated products "
                                 "(e.g. for vaccines).")
    description = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Campaign(CompanyOwned):
    KINDS = [("vaccination", "Vaccination season"), ("outbreak", "Disease outbreak"),
             ("launch", "Product launch"), ("seasonal", "Seasonal promotion"),
             ("event", "Event / exhibition"), ("other", "Other")]
    DRAFT, ACTIVE, DONE, CANCELLED = "draft", "active", "done", "cancelled"
    STATUSES = [(DRAFT, "Draft"), (ACTIVE, "Running"), (DONE, "Finished"),
                (CANCELLED, "Cancelled")]

    name = models.CharField(max_length=120)
    code = models.CharField(max_length=30, blank=True)
    kind = models.CharField(max_length=12, choices=KINDS, default="vaccination")
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT)
    product_line = models.ForeignKey(ProductLine, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    products = models.ManyToManyField("products.Product", blank=True, related_name="+")
    species = models.ManyToManyField(Species, blank=True, related_name="+")
    regions = models.ManyToManyField(Region, blank=True, related_name="+")
    segments = models.ManyToManyField(Segment, blank=True, related_name="campaigns")
    start_date = models.DateField()
    end_date = models.DateField()
    owner = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="+")
    budget = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    target_revenue = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    description = models.TextField(blank=True, help_text="Message, disease, schedule")

    class Meta:
        ordering = ["-start_date"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("crm:campaign_detail", args=[self.pk])

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "The campaign ends before it starts."})


class CampaignTarget(models.Model):
    TO_CONTACT, CONTACTED, INTERESTED, CONVERTED, DECLINED = (
        "todo", "contacted", "interested", "converted", "declined")
    STATUSES = [(TO_CONTACT, "To contact"), (CONTACTED, "Contacted"),
                (INTERESTED, "Interested"), (CONVERTED, "Opportunity created"),
                (DECLINED, "Not interested")]

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="targets")
    partner = models.ForeignKey("contacts.Partner", on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(USER, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+", verbose_name="rep")
    status = models.CharField(max_length=10, choices=STATUSES, default=TO_CONTACT)
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("campaign", "partner")]
        ordering = ["partner__name"]

    def __str__(self):
        return f"{self.partner} in {self.campaign}"
