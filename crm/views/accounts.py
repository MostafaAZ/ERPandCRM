"""Accounts: the CRM profile on top of contacts."""
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from contacts.models import Partner, PartnerType
from core.access import role_required
from core.models import Region
from core.services import audit

from .. import forms as f
from .. import integrations, services
from ..access import EDIT_ROLES, VIEW_ROLES, sees_all, visible_activities, visible_leads
from ..models import AccountProfile, ActivityPlan, KeyPerson, ProductLine


def accounts_for(request):
    return Partner.objects.for_company(request.company).filter(
        is_company=True, parent__isnull=True, is_vendor=False).filter(
        Q(is_customer=True) | Q(crm_profile__isnull=False))


@role_required(*VIEW_ROLES)
def account_list(request):
    qs = accounts_for(request).select_related("partner_type", "region", "salesperson",
                                              "crm_profile")
    g = request.GET
    q = g.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(name_ar__icontains=q) | Q(ref__icontains=q) |
                       Q(phone__icontains=q) | Q(email__icontains=q))
    if g.get("type"):
        qs = qs.filter(partner_type_id=g["type"])
    if g.get("region"):
        qs = qs.filter(region_id=g["region"])
    if g.get("status"):
        if g["status"] == "active":
            qs = qs.filter(Q(crm_profile__status="active") | Q(crm_profile__isnull=True))
        else:
            qs = qs.filter(crm_profile__status=g["status"])
    if g.get("tier"):
        qs = qs.filter(crm_profile__tier=g["tier"])
    if g.get("line"):
        qs = qs.filter(crm_profile__reps__product_line_id=g["line"])
    if g.get("mine") == "1" or (not sees_all(request.user) and g.get("mine") != "0"):
        qs = qs.filter(Q(salesperson=request.user) | Q(crm_profile__reps__user=request.user))
    page = Paginator(qs.distinct().order_by("name"), 50).get_page(g.get("page"))
    return render(request, "crm/accounts.html", {
        "page_obj": page, "q": q, "g": g,
        "types": PartnerType.objects.filter(is_active=True),
        "regions": Region.objects.filter(country=request.company.country, is_active=True),
        "lines": ProductLine.objects.filter(company=request.company, is_active=True),
        "statuses": AccountProfile.STATUSES, "tiers": AccountProfile.TIERS,
        "mine_default": not sees_all(request.user),
        "can_edit": request.user.has_role(*EDIT_ROLES)})


@role_required(*VIEW_ROLES)
def account_detail(request, pk):
    p = get_object_or_404(accounts_for(request).select_related(
        "partner_type", "region", "salesperson"), pk=pk)
    profile = getattr(p, "crm_profile", None)
    leads = visible_leads(request).filter(Q(partner=p) | Q(partner__parent=p)).select_related(
        "stage", "user")
    acts = visible_activities(request).filter(Q(partner=p) | Q(lead__partner=p)).select_related(
        "activity_type", "user").distinct()
    acts = list(acts)
    done_acts = sorted((a for a in acts if a.done), key=lambda a: a.done_at or a.created_at,
                       reverse=True)
    summary = integrations.customer_sales_summary(request.company, p)
    from ..record import first_type, next_activity
    open_leads = [x for x in leads if x.status == "open"]
    planned = [a for a in acts if not a.done]
    nxt = next_activity(planned)
    lots = integrations.near_expiry_lots(request.company, customer=p) if p.is_customer else []
    offer_type = first_type(request.company, "offer")
    last_visit = next((a for a in done_acts if a.activity_type.category == "visit"), None)
    licences = list(p.licences.select_related("licence_type"))
    docs = integrations.customer_orders(request.company, p)
    return render(request, "crm/account_detail.html", {
        "p": p, "profile": profile,
        "people": profile.people.select_related("person") if profile else [],
        "reps": profile.reps.select_related("product_line", "user") if profile else [],
        "open_leads": open_leads,
        "closed_leads": [x for x in leads if x.status in ("won", "lost")][:10],
        "pipeline_value": sum((x.expected_revenue for x in open_leads
                               if x.kind == "opportunity"), Decimal(0)),
        "planned": planned[:30], "history": done_acts[:30],
        "next_act": nxt, "last_visit": last_visit,
        "visit_due": _visit_due(profile, last_visit, request.company),
        "missing": p.missing_licences_to_buy() if p.is_customer else [],
        "licences": licences, "lots": lots, "offer_type": offer_type, "docs": docs,
        "sales_ready": integrations.erp_available("sales"),
        "inventory_ready": integrations.erp_available("inventory"),
        "summary": summary, "plans": ActivityPlan.objects.filter(
            company=request.company, applies_to=ActivityPlan.ACCOUNT, is_active=True),
        "plan_query": f"partner={p.pk}", "today": timezone.localdate(),
        "can_edit": request.user.has_role(*EDIT_ROLES)})


def _visit_due(profile, last_visit, company):
    """The date the next routine visit is due, from the visit interval."""
    from datetime import timedelta

    from core.rules import rule_int
    days = (profile.visit_interval_days if profile and profile.visit_interval_days else
            rule_int("crm_visit_interval_days", company))
    if last_visit is None or last_visit.done_at is None:
        return None
    return timezone.localtime(last_visit.done_at).date() + timedelta(days=days)


@role_required(*EDIT_ROLES)
def account_edit(request, pk):
    p = get_object_or_404(Partner.objects.for_company(request.company).filter(
        is_company=True, parent__isnull=True), pk=pk)
    profile = getattr(p, "crm_profile", None) or AccountProfile(
        company=request.company, partner=p,
        status=AccountProfile.ACTIVE if p.is_customer else AccountProfile.PROSPECT)
    form = f.AccountForm(request.POST or None, instance=profile, company=request.company,
                         partner=p)
    fs = f.account_rep_formset(request.company, request.POST or None, instance=profile,
                               prefix="reps")
    if request.method == "POST" and form.is_valid() and fs.is_valid():
        new = profile.pk is None
        old_status = "" if new else AccountProfile.objects.get(pk=profile.pk).status
        form.save()
        form.save_partner()
        fs.instance = form.instance
        fs.save()
        audit(request.user, "create" if new else "update", f"Saved CRM account {p}",
              f"PARTNER-{p.pk}", old=old_status, new=form.instance.status, request=request)
        messages.success(request, "Account saved.")
        return redirect("crm:account_detail", pk=p.pk)
    return render(request, "crm/form.html", {
        "title": f"CRM account: {p}", "form": form,
        "formsets": [{"title": "Reps per product line", "formset": fs}],
        "intro": "Business type, region, species, herd size and main rep are saved on the "
                 "contact; the rest is the CRM profile.",
        "back": f"/crm/accounts/{p.pk}/"})


@role_required(*EDIT_ROLES)
def account_new(request):
    """Open a CRM profile for an existing contact (prospect or customer)."""
    q = request.GET.get("q", "").strip()
    found = []
    if q:
        found = Partner.objects.for_company(request.company).filter(
            is_company=True, parent__isnull=True, is_vendor=False, name__icontains=q,
            crm_profile__isnull=True)[:30]
    return render(request, "crm/account_new.html", {"q": q, "found": found})


@role_required(*EDIT_ROLES)
def person_edit(request, account_pk, pk=None):
    p = get_object_or_404(accounts_for(request), pk=account_pk)
    profile = services.ensure_profile(p)
    obj = get_object_or_404(KeyPerson, pk=pk, account=profile) if pk else None
    form = f.KeyPersonForm(request.POST or None, instance=obj, account=profile)
    if request.method == "POST" and "delete" in request.POST and obj is not None:
        obj.delete()
        audit(request.user, "delete", f"Removed key person {obj} from {p}", f"PARTNER-{p.pk}",
              request=request)
        return redirect("crm:account_detail", pk=p.pk)
    if request.method == "POST" and form.is_valid():
        kp = form.save()
        audit(request.user, "update", f"Saved key person {kp} at {p}", f"PARTNER-{p.pk}",
              request=request)
        messages.success(request, "Key person saved.")
        return redirect("crm:account_detail", pk=p.pk)
    return render(request, "crm/form.html", {
        "title": f"Key person at {p}", "form": form, "back": f"/crm/accounts/{p.pk}/",
        "can_delete": obj is not None,
        "intro": "Veterinarians and decision makers. Pick a person already recorded under "
                 "the contact, or add a new one."})


@role_required(*EDIT_ROLES)
@require_POST
def account_plan(request, pk):
    p = get_object_or_404(accounts_for(request), pk=pk)
    plan = get_object_or_404(ActivityPlan, pk=request.POST.get("plan"), company=request.company)
    created = services.launch_plan(plan, request.user, partner=p, request=request)
    messages.success(request, f"{len(created)} activities planned from {plan}.")
    return redirect("crm:account_detail", pk=p.pk)
