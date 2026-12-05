from django import forms
from django.forms import inlineformset_factory

from contacts.models import Partner
from core.forms import StyledForm, StyledModelForm
from core.models import ReasonCode, Region, User

from . import models as m


class CompanyFormMixin:
    """Limits every choice list to the current company: company-owned records,
    the company's users and the regions of its country."""

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        if company is None:
            return
        for f in self.fields.values():
            qs = getattr(f, "queryset", None)
            if qs is None:
                continue
            model = qs.model
            if model is User:
                f.queryset = company.users.filter(is_active=True).order_by("first_name")
            elif model is Region:
                f.queryset = qs.filter(country=company.country, is_active=True)
            elif model is Partner:
                f.queryset = qs.filter(company=company)
            elif any(x.name == "company" for x in model._meta.fields):
                f.queryset = qs.filter(company=company)


class CForm(CompanyFormMixin, StyledModelForm):
    pass


def cform(model, fields, widgets=None, labels=None):
    meta = type("Meta", (), {"model": model, "fields": fields, "widgets": widgets or {},
                             "labels": labels or {}})
    return type(f"{model.__name__}Form", (CForm,), {"Meta": meta})


CHECKS = forms.CheckboxSelectMultiple
DATE = forms.DateInput

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
ProductLineForm = cform(m.ProductLine, ["name", "code", "categories", "description",
                                        "is_active"], {"categories": CHECKS})
SalesTeamForm = cform(m.SalesTeam, ["name", "product_line", "leader", "regions", "uses_leads",
                                    "is_active"], {"regions": CHECKS})
TeamMemberForm = cform(m.TeamMember, ["user", "regions", "auto_assign", "max_open",
                                      "is_active"], {"regions": CHECKS})
StageForm = cform(m.Stage, ["team", "name", "sequence", "probability", "is_won", "folded",
                            "requirements"])
SalesTargetForm = cform(m.SalesTarget, ["team", "user", "month", "revenue", "won_deals",
                                        "visits"], {"month": DATE})
AssignmentRuleForm = cform(m.AssignmentRule, ["name", "sequence", "team", "user", "regions",
                                              "product_line", "account_types", "min_score",
                                              "is_active"],
                           {"regions": CHECKS, "account_types": CHECKS})
ScoringRuleForm = cform(m.ScoringRule, ["name", "criterion", "value", "points", "is_active"])
ActivityTypeForm = cform(m.ActivityType, ["name", "category", "default_days",
                                          "default_summary", "next_type", "is_active"])
ActivityPlanForm = cform(m.ActivityPlan, ["name", "applies_to", "description", "is_active"])


class PlanStepForm(CompanyFormMixin, StyledModelForm):
    class Meta:
        model = m.ActivityPlanStep
        fields = ["activity_type", "summary", "days_after", "assign_to", "user"]


def plan_step_formset(company, *args, **kwargs):
    FS = inlineformset_factory(m.ActivityPlan, m.ActivityPlanStep, form=PlanStepForm, extra=2,
                               can_delete=True)
    fs = FS(*args, **kwargs, form_kwargs={"company": company})
    return fs


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
class AccountForm(CompanyFormMixin, StyledModelForm):
    """CRM profile plus the animal-health fields kept on the partner."""

    partner_type = forms.ModelChoiceField(queryset=None, required=False, label="Business type")
    region = forms.ModelChoiceField(queryset=Region.objects.all(), required=False)
    species = forms.ModelMultipleChoiceField(queryset=None, required=False, widget=CHECKS)
    herd_size = forms.IntegerField(required=False, min_value=0, label="Herd / flock size")
    salesperson = forms.ModelChoiceField(queryset=User.objects.all(), required=False,
                                         label="Main rep")

    class Meta:
        model = m.AccountProfile
        fields = ["status", "tier", "potential", "sites", "visit_interval_days", "competitors",
                  "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, partner=None, **kwargs):
        from contacts.models import PartnerType
        from core.models import Species

        super().__init__(*args, **kwargs)
        self.partner = partner
        self.fields["partner_type"].queryset = PartnerType.objects.filter(is_active=True)
        self.fields["species"].queryset = Species.objects.filter(is_active=True)
        if partner is not None and not self.is_bound:
            for f in ("partner_type", "region", "herd_size", "salesperson"):
                self.initial[f] = getattr(partner, f)
            self.initial["species"] = list(partner.species.values_list("pk", flat=True))
        order = ["partner_type", "region", "species", "herd_size", "salesperson"]
        self.order_fields(order + [f for f in self.fields if f not in order])

    def save_partner(self):
        p = self.partner
        for f in ("partner_type", "region", "herd_size", "salesperson"):
            setattr(p, f, self.cleaned_data.get(f))
        p.save()
        p.species.set(self.cleaned_data.get("species") or [])


class AccountRepForm(CompanyFormMixin, StyledModelForm):
    class Meta:
        model = m.AccountRep
        fields = ["product_line", "user"]


def account_rep_formset(company, *args, **kwargs):
    FS = inlineformset_factory(m.AccountProfile, m.AccountRep, form=AccountRepForm, extra=1,
                               can_delete=True)
    return FS(*args, **kwargs, form_kwargs={"company": company})


class KeyPersonForm(StyledModelForm):
    """A key person: picks an existing person under the account or creates
    one."""

    new_name = forms.CharField(required=False, label="Or add a new person: name")
    new_job_title = forms.CharField(required=False, label="Job title")
    new_phone = forms.CharField(required=False, label="Mobile")
    new_email = forms.EmailField(required=False, label="Email")

    class Meta:
        model = m.KeyPerson
        fields = ["person", "role", "influence", "is_primary", "notes"]

    def __init__(self, *args, account=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.account = account
        self.fields["person"].required = False
        self.fields["person"].queryset = account.partner.children.filter(is_company=False)

    def clean(self):
        data = super().clean()
        if not data.get("person") and not data.get("new_name"):
            raise forms.ValidationError("Choose a person or enter a new one.")
        return data

    def save(self, commit=True):
        kp = super().save(commit=False)
        d = self.cleaned_data
        if not d.get("person"):
            parent = self.account.partner
            kp.person = Partner.objects.create(
                company=parent.company, parent=parent, is_company=False, name=d["new_name"],
                job_title=d.get("new_job_title", ""), mobile=d.get("new_phone", ""),
                email=d.get("new_email", ""), is_customer=parent.is_customer)
        kp.account = self.account
        if commit:
            kp.save()
            if kp.is_primary:
                self.account.people.exclude(pk=kp.pk).update(is_primary=False)
        return kp


# ---------------------------------------------------------------------------
# Leads
# ---------------------------------------------------------------------------
class LeadForm(CForm):
    class Meta:
        model = m.Lead
        fields = ["kind", "name", "partner", "company_name", "contact_name", "job_title",
                  "email", "phone", "city", "region", "account_type", "species", "herd_size",
                  "product_line", "team", "user", "expected_revenue", "expected_close",
                  "priority", "source", "campaign", "description"]
        widgets = {"species": CHECKS, "expected_close": DATE,
                   "description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["partner"].queryset = self.fields["partner"].queryset.filter(
            is_company=True, is_vendor=False)
        self.fields["partner"].help_text = "Existing customer, if any"

    def clean(self):
        d = super().clean()
        if not d.get("partner") and not (d.get("company_name") or d.get("contact_name")):
            raise forms.ValidationError("Enter the customer, or the prospect's company or "
                                        "contact name.")
        team, user = d.get("team"), d.get("user")
        if team and user and not team.members.filter(user=user, is_active=True).exists() \
                and team.leader_id != user.pk:
            self.add_error("user", f"{user} is not a member of {team}.")
        return d


class LeadProductForm(CompanyFormMixin, StyledModelForm):
    class Meta:
        model = m.LeadProduct
        fields = ["product", "quantity", "price_unit", "note"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = self.fields["product"].queryset.filter(is_active=True)


def lead_product_formset(company, *args, **kwargs):
    FS = inlineformset_factory(m.Lead, m.LeadProduct, form=LeadProductForm, extra=2,
                               can_delete=True)
    return FS(*args, **kwargs, form_kwargs={"company": company})


class LostForm(StyledForm):
    reason = forms.ModelChoiceField(queryset=ReasonCode.objects.filter(kind="lost-reason",
                                                                       is_active=True))
    note = forms.CharField(required=False, max_length=255, label="Closing note")


class ConvertForm(CompanyFormMixin, StyledForm):
    action = forms.ChoiceField(choices=[("create", "Create a new customer from the lead"),
                                        ("link", "Link to an existing customer"),
                                        ("none", "Do not link a customer")],
                               widget=forms.RadioSelect)
    partner = forms.ModelChoiceField(queryset=Partner.objects.filter(is_company=True),
                                     required=False, label="Existing customer")
    team = forms.ModelChoiceField(queryset=m.SalesTeam.objects.filter(is_active=True),
                                  required=False, label="Sales team")
    user = forms.ModelChoiceField(queryset=User.objects.all(), required=False,
                                  label="Salesperson")
    merge_with = forms.ModelMultipleChoiceField(queryset=m.Lead.objects.none(), required=False,
                                                widget=CHECKS,
                                                label="Merge these similar records into it")

    def clean(self):
        d = super().clean()
        if d.get("action") == "link" and not d.get("partner"):
            self.add_error("partner", "Choose the customer to link.")
        return d


class ImportForm(StyledForm):
    file = forms.FileField(help_text="CSV file, UTF-8, first row = column names")
    kind = forms.ChoiceField(choices=m.Lead.KINDS, initial=m.Lead.LEAD, label="Import as")
    skip_duplicates = forms.BooleanField(required=False, initial=True,
                                         label="Skip rows that match an open lead")


# ---------------------------------------------------------------------------
# Activities and routes
# ---------------------------------------------------------------------------
class ActivityForm(CForm):
    class Meta:
        model = m.Activity
        fields = ["activity_type", "summary", "due_date", "due_time", "duration_minutes", "user",
                  "lead", "partner", "campaign", "note", "product", "lot_ref", "lot_expiry",
                  "offered_qty", "offer_price"]
        widgets = {"due_date": DATE, "lot_expiry": DATE,
                   "due_time": forms.TimeInput(attrs={"type": "time"}),
                   "note": forms.Textarea(attrs={"rows": 3})}
        labels = {"partner": "Account", "lot_ref": "Lot number (near-expiry offer)",
                  "lot_expiry": "Lot expiry date"}

    def __init__(self, *args, leads=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["activity_type"].queryset = self.fields["activity_type"].queryset.filter(
            is_active=True)
        self.fields["partner"].queryset = self.fields["partner"].queryset.filter(
            is_company=True, is_vendor=False)
        if leads is not None:
            self.fields["lead"].queryset = leads.filter(active=True)
        self.fields["lead"].label = "Lead / opportunity"


class QuickLogForm(StyledForm):
    outcome = forms.CharField(widget=forms.Textarea(attrs={"rows": 4, "autofocus": True}),
                              label="What happened?",
                              help_text="Who you met, what was discussed, what was agreed.")
    summary = forms.CharField(required=False, max_length=160, label="Title (optional)")
    follow_up = forms.DateField(required=False, widget=DATE, label="Follow-up call on")


class ActivityDoneForm(StyledForm):
    outcome = forms.CharField(widget=forms.Textarea(attrs={"rows": 4}), required=False,
                              label="Outcome / visit report")
    products_presented = forms.ModelMultipleChoiceField(queryset=None, required=False,
                                                        widget=CHECKS)
    offer_outcome = forms.ChoiceField(choices=[("", "–")] + m.Activity.OFFER_OUTCOMES,
                                      required=False, label="Customer's answer to the offer")
    next_type = forms.ModelChoiceField(queryset=None, required=False,
                                       label="Plan a follow-up")
    next_date = forms.DateField(required=False, widget=DATE, label="Follow-up date")
    next_summary = forms.CharField(required=False, max_length=160, label="Follow-up summary")

    def __init__(self, *args, company=None, **kwargs):
        from products.models import Product

        super().__init__(*args, **kwargs)
        self.fields["products_presented"].queryset = Product.objects.filter(company=company,
                                                                            is_active=True)
        self.fields["next_type"].queryset = m.ActivityType.objects.filter(company=company,
                                                                          is_active=True)


class SampleForm(CompanyFormMixin, StyledModelForm):
    class Meta:
        model = m.ActivitySample
        fields = ["product", "quantity", "lot_ref"]


def sample_formset(company, *args, **kwargs):
    FS = inlineformset_factory(m.Activity, m.ActivitySample, form=SampleForm, extra=2,
                               can_delete=True)
    return FS(*args, **kwargs, form_kwargs={"company": company})


class RouteForm(CForm):
    class Meta:
        model = m.VisitRoute
        fields = ["user", "date", "region", "start_point", "notes"]
        widgets = {"date": DATE, "notes": forms.Textarea(attrs={"rows": 2})}


# ---------------------------------------------------------------------------
# Segments and campaigns
# ---------------------------------------------------------------------------
SegmentForm = cform(m.Segment, ["name", "account_types", "species", "regions", "min_herd_size",
                                "statuses", "tiers", "rep", "customers_only", "cold_chain_only",
                                "description"],
                    {"account_types": CHECKS, "species": CHECKS, "regions": CHECKS})


class CampaignForm(CForm):
    class Meta:
        model = m.Campaign
        fields = ["name", "code", "kind", "status", "product_line", "start_date", "end_date",
                  "owner", "budget", "target_revenue", "segments", "regions", "species",
                  "products", "description"]
        widgets = {"start_date": DATE, "end_date": DATE, "segments": CHECKS,
                   "regions": CHECKS, "species": CHECKS, "products": CHECKS,
                   "description": forms.Textarea(attrs={"rows": 3})}


class TargetActionForm(CompanyFormMixin, StyledForm):
    ACTIONS = [("activity", "Plan an activity for each"),
               ("opportunity", "Create an opportunity for each"),
               ("contacted", "Mark as contacted"), ("interested", "Mark as interested"),
               ("declined", "Mark as not interested"), ("remove", "Remove from the list")]
    action = forms.ChoiceField(choices=ACTIONS)
    activity_type = forms.ModelChoiceField(queryset=m.ActivityType.objects.all(), required=False)
    due_date = forms.DateField(required=False, widget=DATE)
