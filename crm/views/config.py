"""Sales teams and CRM configuration."""
from datetime import date

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import role_required
from core.services import audit

from .. import forms as f
from .. import integrations, services
from ..access import MANAGE_ROLES, VIEW_ROLES
from ..models import (ActivityPlan, ActivityType, AssignmentRule, Lead, ProductLine, SalesTarget,
                      SalesTeam, ScoringRule, Stage, TeamMember)
from .common import CompanyCrud, save_audited

product_lines = CompanyCrud(
    ProductLine, f.ProductLineForm, title="Product lines", base="/crm/settings/product-lines/",
    columns=[("Name", "name"), ("Code", "code"), ("Description", "description"),
             ("Active", "is_active")], search=["name", "code"],
    intro="Groups of product categories sold by their own reps, e.g. vaccines and "
          "medicaments, or feed additives.")
stages = CompanyCrud(
    Stage, f.StageForm, title="Pipeline stages", base="/crm/settings/stages/",
    columns=[("Name", "name"), ("Team", "team"), ("Sequence", "sequence"),
             ("Probability %", "probability"), ("Won", "is_won"), ("Folded", "folded")],
    ordering=["team__name", "sequence"],
    intro="Stages without a team are shared by every team that has no stages of its own.")
targets = CompanyCrud(
    SalesTarget, f.SalesTargetForm, title="Sales targets", base="/crm/settings/targets/",
    columns=[("Month", "month"), ("Team", "team"), ("Rep", "user"), ("Revenue", "revenue"),
             ("Won deals", "won_deals"), ("Visits", "visits")])
assignment_rules = CompanyCrud(
    AssignmentRule, f.AssignmentRuleForm, title="Assignment rules",
    base="/crm/settings/assignment/",
    columns=[("Name", "name"), ("Sequence", "sequence"), ("Product line", "product_line"),
             ("Team", "team"), ("Rep", "user"), ("Minimum score", "min_score"),
             ("Active", "is_active")],
    intro="New leads without a salesperson go to the first matching rule: by territory "
          "(region), product line, business type and score. Without a fixed rep, the team "
          "member covering the region with the fewest open leads gets it.")
scoring_rules = CompanyCrud(
    ScoringRule, f.ScoringRuleForm, title="Lead scoring rules", base="/crm/settings/scoring/",
    columns=[("Rule", "name"), ("Criterion", "criterion"), ("Value", "value"),
             ("Points", "points"), ("Active", "is_active")],
    intro="A lead's score is the sum of the points of the rules it matches, from 0 to 100. "
          "Hot and warm thresholds are business rules.")
activity_types = CompanyCrud(
    ActivityType, f.ActivityTypeForm, title="Activity types", base="/crm/settings/activity-types/",
    columns=[("Name", "name"), ("Category", "category"), ("Due after (days)", "default_days"),
             ("Follow-up", "next_type"), ("Active", "is_active")])


@role_required(*MANAGE_ROLES)
def settings_hub(request):
    c = request.company
    items = [
        ("Sales teams", "/crm/teams/", SalesTeam.objects.filter(company=c).count(),
         "Teams by product line and territory, members, own pipeline"),
        ("Product lines", product_lines.base, ProductLine.objects.filter(company=c).count(),
         "Groups of product categories"),
        ("Pipeline stages", stages.base, Stage.objects.filter(company=c).count(),
         "Shared and per-team stages with default probability"),
        ("Sales targets", targets.base, SalesTarget.objects.filter(company=c).count(),
         "Monthly targets per team and rep"),
        ("Assignment rules", assignment_rules.base,
         AssignmentRule.objects.filter(company=c).count(), "Who gets new leads"),
        ("Lead scoring rules", scoring_rules.base, ScoringRule.objects.filter(company=c).count(),
         "Points for what makes a lead promising"),
        ("Activity types", activity_types.base, ActivityType.objects.filter(company=c).count(),
         "Calls, visits, offers… and their follow-ups"),
        ("Activity plans", "/crm/settings/plans/", ActivityPlan.objects.filter(company=c).count(),
         "Series of activities launched in one click"),
        ("Lost reasons", "/settings/reference/reason-codes/", None,
         "Reason codes of kind “lost-reason” (administrator)"),
        ("Business rules", "/settings/rules/", None, "CRM thresholds (module crm)"),
    ]
    return render(request, "crm/settings.html", {"items": items,
                                                 "integrations": integrations.status_summary()})


@role_required(*MANAGE_ROLES)
@require_POST
def rescore_all(request):
    n = 0
    for lead in Lead.objects.filter(company=request.company).open():
        services.apply_score(lead)
        n += 1
    audit(request.user, "update", f"Recomputed the score of {n} leads", "CRM-SCORING",
          request=request)
    messages.success(request, f"{n} scores recomputed.")
    return redirect(scoring_rules.base)


# ---------------------------------------------------------------------------
# Activity plans (with steps)
# ---------------------------------------------------------------------------
@role_required(*MANAGE_ROLES)
def plans(request):
    return render(request, "crm/plans.html", {
        "items": ActivityPlan.objects.filter(company=request.company).annotate(
            n=Count("steps"))})


@role_required(*MANAGE_ROLES)
def plan_edit(request, pk=None):
    obj = get_object_or_404(ActivityPlan, pk=pk, company=request.company) if pk else None
    form = f.ActivityPlanForm(request.POST or None, instance=obj, company=request.company)
    fs = f.plan_step_formset(request.company, request.POST or None, instance=obj or ActivityPlan(),
                             prefix="steps")
    if request.method == "POST" and form.is_valid() and fs.is_valid():
        if obj is None:
            form.instance.company = request.company
        plan = save_audited(request, form.instance, form, "activity plan", new=obj is None)
        fs.instance = plan
        fs.save()
        messages.success(request, "Activity plan saved.")
        return redirect("crm:plans")
    return render(request, "crm/form.html", {
        "title": f"Edit activity plan: {obj}" if obj else "New activity plan", "form": form,
        "formsets": [{"title": "Steps", "formset": fs}], "back": "/crm/settings/plans/"})


# ---------------------------------------------------------------------------
# Sales teams
# ---------------------------------------------------------------------------
def month_start(d=None):
    d = d or timezone.localdate()
    return d.replace(day=1)


def next_month(d):
    return date(d.year + d.month // 12, d.month % 12 + 1, 1)


def achievement(company, team, user, month):
    """Won revenue, won deals and done visits in a month, for a team or a rep."""
    end = next_month(month)
    won = Lead.objects.filter(company=company, won_at__date__gte=month, won_at__date__lt=end)
    from ..models import Activity
    visits = Activity.objects.filter(company=company, done=True,
                                     activity_type__category=ActivityType.VISIT,
                                     due_date__gte=month, due_date__lt=end)
    if user is not None:
        won, visits = won.filter(user=user), visits.filter(user=user)
    else:
        won = won.filter(team=team)
        visits = visits.filter(user__in=team.members.values("user"))
    return {"revenue": won.aggregate(s=Sum("expected_revenue"))["s"] or 0,
            "won_deals": won.count(), "visits": visits.count()}


def target_rows(company, month, teams):
    rows = []
    for t in SalesTarget.objects.filter(company=company, month=month, team__in=teams) \
            .select_related("team", "user"):
        a = achievement(company, t.team, t.user, month)
        pct = lambda got, want: round(100 * got / want) if want else None  # noqa: E731
        rows.append({"t": t, "a": a, "revenue_pct": pct(a["revenue"], t.revenue),
                     "deals_pct": pct(a["won_deals"], t.won_deals),
                     "visits_pct": pct(a["visits"], t.visits)})
    return rows


@role_required(*VIEW_ROLES)
def teams(request):
    qs = SalesTeam.objects.filter(company=request.company).select_related(
        "product_line", "leader").prefetch_related("regions").annotate(
        members_n=Count("members", filter=Q(members__is_active=True), distinct=True),
        open_n=Count("leads", filter=Q(leads__active=True, leads__won_at__isnull=True),
                     distinct=True),
        open_value=Sum("leads__expected_revenue",
                       filter=Q(leads__active=True, leads__won_at__isnull=True)))
    month = month_start()
    return render(request, "crm/teams.html", {
        "items": qs, "month": month, "rows": target_rows(request.company, month, qs),
        "can_edit": request.user.has_role(*MANAGE_ROLES)})


@role_required(*VIEW_ROLES)
def team_detail(request, pk):
    team = get_object_or_404(SalesTeam, pk=pk, company=request.company)
    month = month_start()
    members = []
    for m in team.members.select_related("user").prefetch_related("regions"):
        members.append({"m": m, "open": services.open_load(m.user, request.company)})
    return render(request, "crm/team_detail.html", {
        "team": team, "members": members, "stages": team.stages(), "month": month,
        "own_stages": team.own_stages.exists(),
        "rows": target_rows(request.company, month, [team]),
        "history": SalesTarget.objects.filter(team=team).select_related("user")[:24],
        "can_edit": request.user.has_role(*MANAGE_ROLES)})


@role_required(*MANAGE_ROLES)
def team_edit(request, pk=None):
    obj = get_object_or_404(SalesTeam, pk=pk, company=request.company) if pk else None
    form = f.SalesTeamForm(request.POST or None, instance=obj, company=request.company)
    if request.method == "POST" and form.is_valid():
        if obj is None:
            form.instance.company = request.company
        team = save_audited(request, form.instance, form, "sales team", new=obj is None)
        messages.success(request, "Sales team saved.")
        return redirect(team.get_absolute_url())
    return render(request, "crm/form.html", {
        "title": f"Edit {obj}" if obj else "New sales team", "form": form,
        "back": obj.get_absolute_url() if obj else "/crm/teams/"})


@role_required(*MANAGE_ROLES)
def member_edit(request, team_pk, pk=None):
    team = get_object_or_404(SalesTeam, pk=team_pk, company=request.company)
    obj = get_object_or_404(TeamMember, pk=pk, team=team) if pk else None
    form = f.TeamMemberForm(request.POST or None, instance=obj, company=request.company)
    if request.method == "POST" and form.is_valid():
        form.instance.team = team
        user = form.cleaned_data["user"]
        if obj is None and team.members.filter(user=user).exists():
            form.add_error("user", "Already a member of this team.")
        else:
            save_audited(request, form.instance, form, f"member of {team}", new=obj is None)
            messages.success(request, "Member saved.")
            return redirect(team.get_absolute_url())
    return render(request, "crm/form.html", {
        "title": f"{'Edit' if obj else 'Add'} member of {team}", "form": form,
        "back": team.get_absolute_url()})


@role_required(*MANAGE_ROLES)
@require_POST
def copy_stages(request, pk):
    """Give a team its own copy of the shared stages, to change them."""
    team = get_object_or_404(SalesTeam, pk=pk, company=request.company)
    if team.own_stages.exists():
        messages.info(request, "This team already has its own stages.")
    else:
        mapping = {}
        for s in Stage.objects.filter(company=request.company, team__isnull=True):
            new = Stage.objects.create(company=request.company, team=team, name=s.name,
                                       sequence=s.sequence, probability=s.probability,
                                       is_won=s.is_won, folded=s.folded,
                                       requirements=s.requirements)
            mapping[s.pk] = new
        for lead in Lead.objects.filter(team=team, stage_id__in=mapping):
            lead.stage = mapping[lead.stage_id]
            lead.save(update_fields=["stage"])
        audit(request.user, "configuration", f"{team} now has its own pipeline stages",
              f"SALESTEAM-{team.pk}", request=request)
        messages.success(request, "The team now has its own stages. Edit them under "
                                  "CRM settings → Pipeline stages.")
    return redirect(team.get_absolute_url())
