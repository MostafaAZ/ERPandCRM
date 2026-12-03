"""Segments and campaigns."""
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.access import role_required
from core.services import audit

from .. import forms as f
from .. import services
from ..access import CAMPAIGN_ROLES, EDIT_ROLES, VIEW_ROLES, visible_activities, visible_leads
from ..models import ActivityType, Campaign, CampaignTarget, Segment
from .common import save_audited


@role_required(*CAMPAIGN_ROLES)
def segment_list(request):
    items = [(s, services.segment_accounts(s).count())
             for s in Segment.objects.filter(company=request.company)]
    return render(request, "crm/segments.html", {"items": items})


@role_required(*CAMPAIGN_ROLES)
def segment_edit(request, pk=None):
    obj = get_object_or_404(Segment, pk=pk, company=request.company) if pk else None
    form = f.SegmentForm(request.POST or None, instance=obj, company=request.company)
    if request.method == "POST" and form.is_valid():
        if obj is None:
            form.instance.company = request.company
        seg = save_audited(request, form.instance, form, "segment", new=obj is None)
        messages.success(request, "Segment saved.")
        return redirect("crm:segment_detail", pk=seg.pk)
    return render(request, "crm/form.html", {
        "title": f"Edit segment: {obj}" if obj else "New segment", "form": form,
        "back": "/crm/segments/",
        "intro": "Accounts matching every filled-in criterion. Within a list (e.g. "
                 "species), any one matches."})


@role_required(*CAMPAIGN_ROLES)
def segment_detail(request, pk):
    seg = get_object_or_404(Segment, pk=pk, company=request.company)
    accounts = services.segment_accounts(seg).select_related("partner_type", "region",
                                                             "salesperson", "crm_profile")
    return render(request, "crm/segment_detail.html", {"seg": seg, "accounts": accounts[:500],
                                                       "count": accounts.count()})


@role_required(*VIEW_ROLES)
def campaign_list(request):
    items = Campaign.objects.filter(company=request.company).select_related(
        "owner", "product_line")
    if request.GET.get("status"):
        items = items.filter(status=request.GET["status"])
    rows = [(c, services.campaign_results(c)) for c in items]
    return render(request, "crm/campaigns.html", {
        "rows": rows, "statuses": Campaign.STATUSES, "g": request.GET,
        "can_edit": request.user.has_role(*CAMPAIGN_ROLES)})


@role_required(*CAMPAIGN_ROLES)
def campaign_edit(request, pk=None):
    obj = get_object_or_404(Campaign, pk=pk, company=request.company) if pk else None
    form = f.CampaignForm(request.POST or None, instance=obj, company=request.company,
                          initial={"owner": request.user} if obj is None else None)
    if request.method == "POST" and form.is_valid():
        if obj is None:
            form.instance.company = request.company
        c = save_audited(request, form.instance, form, "campaign", new=obj is None)
        messages.success(request, "Campaign saved.")
        return redirect(c.get_absolute_url())
    return render(request, "crm/form.html", {
        "title": f"Edit campaign: {obj}" if obj else "New campaign", "form": form,
        "back": obj.get_absolute_url() if obj else "/crm/campaigns/"})


@role_required(*VIEW_ROLES)
def campaign_detail(request, pk):
    c = get_object_or_404(Campaign, pk=pk, company=request.company)
    targets = c.targets.select_related("partner", "partner__region", "partner__partner_type",
                                       "user", "lead")
    if request.GET.get("status"):
        targets = targets.filter(status=request.GET["status"])
    if request.GET.get("rep"):
        targets = targets.filter(user_id=request.GET["rep"])
    can_edit = request.user.has_role(*CAMPAIGN_ROLES)
    can_work = request.user.has_role(*EDIT_ROLES)
    action_form = f.TargetActionForm(company=request.company)
    action_form.fields["activity_type"].queryset = ActivityType.objects.filter(
        company=request.company, is_active=True)
    return render(request, "crm/campaign_detail.html", {
        "c": c, "r": services.campaign_results(c), "targets": targets, "g": request.GET,
        "statuses": CampaignTarget.STATUSES, "action_form": action_form,
        "leads": visible_leads(request).filter(campaign=c).select_related(
            "stage", "user", "partner")[:100],
        "visible_lead_ids": set(visible_leads(request).filter(campaign=c)
                                .values_list("pk", flat=True)),
        "activities": visible_activities(request).filter(campaign=c).select_related(
            "activity_type", "user", "partner").order_by("done", "due_date")[:100],
        "reps": c.targets.exclude(user=None).values_list("user_id", "user__first_name",
                                                          "user__last_name").distinct(),
        "can_edit": can_edit, "can_work": can_work})


@role_required(*CAMPAIGN_ROLES)
@require_POST
def campaign_build(request, pk):
    c = get_object_or_404(Campaign, pk=pk, company=request.company)
    if not c.segments.exists():
        messages.error(request, "Add at least one segment to the campaign first.")
    else:
        n = services.build_targets(c, request.user, request)
        messages.success(request, f"{n} accounts added to the target list.")
    return redirect(c.get_absolute_url())


@role_required(*EDIT_ROLES)
@require_POST
def campaign_targets(request, pk):
    c = get_object_or_404(Campaign, pk=pk, company=request.company)
    form = f.TargetActionForm(request.POST, company=request.company)
    ids = request.POST.getlist("ids")
    targets = c.targets.filter(pk__in=ids).select_related("partner", "user")
    if not request.user.has_role(*CAMPAIGN_ROLES):
        targets = targets.filter(user=request.user)  # reps work their own targets
    if not form.is_valid() or not targets:
        messages.error(request, "Tick at least one account and choose an action.")
        return redirect(c.get_absolute_url())
    action = form.cleaned_data["action"]
    if action == "activity":
        t = form.cleaned_data.get("activity_type")
        if t is None:
            messages.error(request, "Choose the activity type.")
            return redirect(c.get_absolute_url())
        n = services.campaign_activities(c, targets, t, request.user,
                                         form.cleaned_data.get("due_date"), request=request)
        messages.success(request, f"{n} activities planned.")
    elif action == "opportunity":
        n = services.campaign_opportunities(c, targets, request.user, request)
        messages.success(request, f"{n} opportunities created.")
    elif action == "remove":
        if not request.user.has_role(*CAMPAIGN_ROLES):
            messages.error(request, "Only marketing or the sales manager can change the list.")
            return redirect(c.get_absolute_url())
        n = targets.count()
        targets.delete()
        messages.success(request, f"{n} accounts removed.")
    else:
        n = targets.exclude(status=CampaignTarget.CONVERTED).update(status=action)
        messages.success(request, f"{n} accounts updated.")
    audit(request.user, "update", f"Campaign {c}: {action} on {len(ids)} targets",
          f"CAMPAIGN-{c.pk}", request=request)
    return redirect(c.get_absolute_url())
