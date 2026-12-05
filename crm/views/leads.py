"""Leads, opportunities and the pipeline."""
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from contacts.models import Partner
from core.access import role_required
from core.models import ReasonCode
from core.rules import rule_int
from core.services import audit

from .. import forms as f
from .. import importers, integrations, services
from ..access import EDIT_ROLES, MANAGE_ROLES, VIEW_ROLES, can_edit_lead, sees_all, visible_leads
from ..models import ActivityPlan, Lead, SalesTeam, Stage
from ..services import CrmError


def get_lead(request, pk, edit=False):
    lead = get_object_or_404(visible_leads(request).select_related(
        "partner", "team", "user", "stage", "region", "account_type", "product_line",
        "campaign", "lost_reason"), pk=pk)
    if edit and not can_edit_lead(request.user, lead):
        raise PermissionDenied("You cannot change this record.")
    return lead


def _back(lead):
    return redirect(lead.get_absolute_url())


def _run(request, lead, fn, *args, ok="", **kw):
    try:
        fn(*args, **kw)
    except CrmError as e:
        messages.error(request, str(e))
    else:
        if ok:
            messages.success(request, ok)
    return _back(lead)


def filter_leads(request, qs):
    g = request.GET
    q = g.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(number__icontains=q) |
                       Q(company_name__icontains=q) | Q(contact_name__icontains=q) |
                       Q(email__icontains=q) | Q(phone__icontains=q) |
                       Q(partner__name__icontains=q))
    status = g.get("status", "open")
    if status == "open":
        qs = qs.open()
    elif status == "won":
        qs = qs.filter(won_at__isnull=False)
    elif status == "lost":
        qs = qs.filter(active=False, merged_into__isnull=True)
    for key, field in (("team", "team_id"), ("user", "user_id"), ("stage", "stage_id"),
                       ("line", "product_line_id"), ("region", "region_id"),
                       ("campaign", "campaign_id"), ("source", "source"),
                       ("reason", "lost_reason_id")):
        if g.get(key):
            qs = qs.filter(**{field: g[key]})
    if g.get("mine") == "1":
        qs = qs.filter(user=request.user)
    if g.get("unassigned") == "1":
        qs = qs.filter(user__isnull=True)
    if g.get("grade") in ("hot", "warm", "cold"):
        hot, warm = rule_int("crm_score_hot", request.company), rule_int("crm_score_warm",
                                                                         request.company)
        qs = qs.filter(**{"hot": {"score__gte": hot},
                          "warm": {"score__gte": warm, "score__lt": hot},
                          "cold": {"score__lt": warm}}[g["grade"]])
    if g.get("stale") == "1":
        from ..models import Activity
        days = rule_int("crm_stale_opportunity_days", request.company)
        qs = qs.filter(updated_at__lt=timezone.now() - timedelta(days=days)).exclude(
            pk__in=Activity.objects.filter(company=request.company, done=False).values(
                "lead_id"))
    return qs, status


def _filters_ctx(request):
    from core.models import Region

    from ..models import Campaign, ProductLine
    c = request.company
    return {"teams": SalesTeam.objects.filter(company=c, is_active=True),
            "users": c.users.filter(is_active=True, roles__code__in=("sales", "sales_manager"))
            .distinct().order_by("first_name"),
            "lines": ProductLine.objects.filter(company=c, is_active=True),
            "regions": Region.objects.filter(country=c.country, is_active=True),
            "campaigns": Campaign.objects.filter(company=c),
            "sources": Lead.SOURCES,
            "reasons": ReasonCode.objects.filter(kind="lost-reason")}


def _list(request, kind):
    qs = visible_leads(request).filter(kind=kind).select_related(
        "partner", "team", "user", "stage", "region")
    qs, status = filter_leads(request, qs)
    order = request.GET.get("order", "")
    if order in ("score", "-score", "expected_revenue", "-expected_revenue", "expected_close",
                 "-created_at", "created_at"):
        qs = qs.order_by(order, "-pk")
    total = qs.aggregate(s=Sum("expected_revenue"))["s"] or Decimal(0)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    hot, warm = rule_int("crm_score_hot", request.company), rule_int("crm_score_warm",
                                                                     request.company)
    return render(request, "crm/leads.html", {
        "page_obj": page, "kind": kind, "status": status, "g": request.GET, "total": total,
        "count": page.paginator.count, "hot": hot, "warm": warm,
        "title": "Leads" if kind == Lead.LEAD else "Opportunities",
        "can_edit": request.user.has_role(*EDIT_ROLES),
        "can_manage": request.user.has_role(*MANAGE_ROLES), **_filters_ctx(request)})


@role_required(*VIEW_ROLES)
def lead_list(request):
    return _list(request, Lead.LEAD)


@role_required(*VIEW_ROLES)
def opportunity_list(request):
    return _list(request, Lead.OPPORTUNITY)


def _pipeline_team(request):
    c = request.company
    teams = SalesTeam.objects.filter(company=c, is_active=True)
    if not sees_all(request.user):
        mine = services.member_teams(request.user, c)
        if mine.exists():
            teams = mine
    tid = request.GET.get("team")
    if tid == "none":
        return teams, None
    if tid:
        return teams, get_object_or_404(SalesTeam, pk=tid, company=c)
    return teams, teams.first()


@role_required(*VIEW_ROLES)
def pipeline(request):
    """Board of open opportunities by stage for one pipeline.

    Scope: ``mine`` (my opportunities), ``team`` (the selected team's) or
    ``all`` (every opportunity on these stages, whatever its team)."""
    from ..models import Activity

    c, u, g = request.company, request.user, request.GET
    teams, team = _pipeline_team(request)
    default_scope = "mine" if u.has_role("sales") and not sees_all(u) else "team"
    scope = g.get("scope") if g.get("scope") in ("mine", "team", "all") else default_scope
    stage_list = list(Stage.for_team(team, c))
    qs = visible_leads(request).filter(kind=Lead.OPPORTUNITY).select_related(
        "partner", "user", "stage")
    qs, _status = filter_leads(request, qs)
    if scope == "all":
        qs = qs.filter(Q(team=team) | Q(stage__in=stage_list)) if team else qs.filter(
            Q(team__isnull=True) | Q(stage__in=stage_list))
    else:
        qs = qs.filter(team=team)
    if scope == "mine":
        qs = qs.filter(user=u)
    show_won = g.get("won") == "1"
    items = list(qs)
    won_stage_ids = {s.pk for s in stage_list if s.is_won}
    if won_stage_ids and not show_won:
        since = timezone.now() - timedelta(days=30)
        recent_won = visible_leads(request).filter(stage__in=won_stage_ids, won_at__gte=since)
        if scope != "all":
            recent_won = recent_won.filter(team=team)
        if scope == "mine":
            recent_won = recent_won.filter(user=u)
        if g.get("user"):
            recent_won = recent_won.filter(user_id=g["user"])
        items = [x for x in items if x.stage_id not in won_stage_ids] + list(
            recent_won.select_related("partner", "user", "stage"))
    today = timezone.localdate()
    nxt = {}
    for a in (Activity.objects.filter(company=c, done=False, lead__in=[x.pk for x in items])
              .select_related("activity_type").order_by("due_date", "due_time", "pk")):
        nxt.setdefault(a.lead_id, a)
    for x in items:
        x.next_act = nxt.get(x.pk)
        x.next_late = bool(x.next_act and x.next_act.due_date < today)
        x.no_next = x.next_act is None and not x.is_won
        x.flagged = x.is_overdue_close or x.next_late
    columns = []
    for s in stage_list:
        col = [x for x in items if x.stage_id == s.pk]
        columns.append({"stage": s, "items": col, "count": len(col),
                        "total": sum((x.expected_revenue for x in col), Decimal(0)),
                        "weighted": sum((x.weighted_revenue for x in col), Decimal(0))})
    no_stage = [x for x in items if x.stage_id is None or x.stage_id not in
                {s.pk for s in stage_list}]
    from .accounts import accounts_for
    return render(request, "crm/pipeline.html", {
        "columns": columns, "no_stage": no_stage, "team": team, "teams": teams, "g": g,
        "scope": scope, "stages": stage_list,
        "can_edit": u.has_role(*EDIT_ROLES), "sees_all": sees_all(u),
        "board_total": sum((col["total"] for col in columns if not col["stage"].is_won),
                           Decimal(0)),
        "board_weighted": sum((col["weighted"] for col in columns if not col["stage"].is_won),
                              Decimal(0)),
        "account_names": accounts_for(request).order_by("name").values_list("name", flat=True)
        [:500] if u.has_role(*EDIT_ROLES) else [],
        "query": g.urlencode(), **_filters_ctx(request)})


@role_required(*EDIT_ROLES)
@require_POST
def pipeline_add(request):
    """Quick-add an opportunity straight into a stage of the board."""
    from .accounts import accounts_for

    c = request.company
    stage = get_object_or_404(Stage, pk=request.POST.get("stage"), company=c)
    team = None
    if request.POST.get("team"):
        team = get_object_or_404(SalesTeam, pk=request.POST["team"], company=c)
    back = request.POST.get("next", "")
    back = back if back.startswith("/crm/pipeline/") else "/crm/pipeline/"
    name = request.POST.get("name", "").strip()[:160]
    customer = request.POST.get("customer", "").strip()[:160]
    if not name and not customer:
        messages.error(request, "Enter a title or a customer.")
        return redirect(back)
    if stage.is_won or stage.pk not in set(Stage.for_team(team, c).values_list("pk", flat=True)):
        messages.error(request, "Add new opportunities to an open stage of this pipeline.")
        return redirect(back)
    try:
        amount = Decimal(request.POST.get("amount", "").replace(",", "") or 0)
    except Exception:
        amount = Decimal(0)
    partner = accounts_for(request).filter(name__iexact=customer).first() if customer else None
    fields = {"partner": partner} if partner else {"company_name": customer}
    if partner:
        fields.update(region=partner.region, account_type=partner.partner_type)
    owner = request.user if (team is None or services.is_team_member(request.user, team)) \
        else None
    x = services.create_lead(c, request.user, request, auto_assign=owner is None,
                             kind=Lead.OPPORTUNITY, name=name or customer, team=team,
                             product_line=team.product_line if team else None, stage=stage,
                             user=owner, expected_revenue=max(amount, Decimal(0)), **fields)
    messages.success(request, f"{x.number} added to {stage}.")
    return redirect(back)


@role_required(*VIEW_ROLES)
def lead_detail(request, pk):
    lead = get_lead(request, pk)
    hot, warm = rule_int("crm_score_hot", request.company), rule_int("crm_score_warm",
                                                                     request.company)
    blockers = integrations.quotation_blockers(lead) if lead.partner_id else {}
    from ..models import Activity
    from ..record import lead_context
    acts = list(Activity.objects.filter(lead=lead).select_related("activity_type", "user"))
    can_edit = can_edit_lead(request.user, lead)
    return render(request, "crm/lead_detail.html", {
        **lead_context(lead, acts, can_edit), "lead": lead, "plan_query": f"lead={lead.pk}",
        "account": lead.partner.commercial_partner if lead.partner_id else None, "products": lead.products.select_related("product", "product__uom"),
        "planned": [a for a in acts if not a.done], "done": [a for a in acts if a.done],
        "stages": Stage.for_team(lead.team, request.company),
        "duplicates": [d for d in services.find_duplicates(lead)
                       if visible_leads(request).filter(pk=d.pk).exists()]
        if lead.status == "open" else [],
        "grade": services.grade(lead.score, request.company), "hot": hot, "warm": warm,
        "can_edit": can_edit,
        "reasons": ReasonCode.objects.filter(kind="lost-reason", is_active=True),
        "plans": ActivityPlan.objects.filter(company=request.company,
                                             applies_to=ActivityPlan.LEAD, is_active=True),
        "blockers": blockers, "sales_ready": integrations.erp_available("sales"),
        "merged_from": lead.merged_from.all(),
        "products_total": sum((lp.subtotal for lp in lead.products.all()), Decimal(0))})


@role_required(*EDIT_ROLES)
def lead_edit(request, pk=None):
    lead = get_lead(request, pk, edit=True) if pk else None
    initial = {}
    if lead is None:
        g = request.GET
        initial = {"kind": g.get("kind", Lead.LEAD)}
        if g.get("partner"):
            p = Partner.objects.for_company(request.company).filter(pk=g["partner"]).first()
            if p:
                initial.update(partner=p, kind=Lead.OPPORTUNITY, region=p.region,
                               account_type=p.partner_type, herd_size=p.herd_size,
                               source="existing", species=list(p.species.all()))
        teams = services.member_teams(request.user, request.company)
        if teams.count() == 1:
            initial.update(team=teams.first(), product_line=teams.first().product_line)
        if request.user.has_role("sales") and not request.user.has_role(*MANAGE_ROLES):
            initial["user"] = request.user
    form = f.LeadForm(request.POST or None, instance=lead, company=request.company,
                      initial=initial)
    if request.method == "POST" and form.is_valid():
        if lead is None:
            d = {k: v for k, v in form.cleaned_data.items()}
            lead = services.create_lead(request.company, request.user, request, **d)
            messages.success(request, f"{lead.get_kind_display()} {lead.number} created"
                             + (f" and assigned to {lead.user}." if lead.user_id else "."))
        else:
            old_user = Lead.objects.get(pk=lead.pk).user_id
            lead = form.save(commit=False)
            if lead.user_id != old_user:
                lead.assigned_at = timezone.now()
            if lead.kind == Lead.OPPORTUNITY and (
                    lead.stage_id is None or lead.stage not in Stage.for_team(lead.team,
                                                                             lead.company)):
                lead.stage = services.first_stage(lead.team, lead.company)
                if not lead.probability_manual and lead.stage:
                    lead.probability = lead.stage.probability
            lead.save()
            form.save_m2m()
            services.apply_score(lead)
            audit(request.user, "update", f"Updated {lead}", f"CRM-{lead.pk}",
                  request=request)
            messages.success(request, "Saved.")
        return _back(lead)
    return render(request, "crm/form.html", {
        "title": f"Edit {lead}" if lead else "New lead or opportunity", "form": form,
        "back": lead.get_absolute_url() if lead else "/crm/leads/"})


@role_required(*EDIT_ROLES)
def lead_products(request, pk):
    lead = get_lead(request, pk, edit=True)
    fs = f.lead_product_formset(request.company, request.POST or None, instance=lead,
                                prefix="products")
    if request.method == "POST" and fs.is_valid():
        fs.save()
        if request.POST.get("set_revenue") and lead.products.exists():
            lead.expected_revenue = sum((lp.subtotal for lp in lead.products.all()), Decimal(0))
            lead.save(update_fields=["expected_revenue", "updated_at"])
        services.apply_score(lead)
        audit(request.user, "update", f"Products of interest of {lead} saved", f"CRM-{lead.pk}",
              request=request)
        messages.success(request, "Products of interest saved.")
        return _back(lead)
    return render(request, "crm/lead_products.html", {"lead": lead, "fs": fs})


@role_required(*EDIT_ROLES)
@require_POST
def lead_stage(request, pk):
    lead = get_lead(request, pk, edit=True)
    stage = get_object_or_404(Stage, pk=request.POST.get("stage"), company=request.company)
    try:
        services.set_stage(lead, stage, request.user, request)
    except CrmError as e:
        if request.headers.get("x-requested-with") == "fetch":
            return JsonResponse({"ok": False, "error": str(e)}, status=400)
        messages.error(request, str(e))
        return _back(lead)
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"ok": True, "probability": lead.probability,
                             "won": lead.is_won})
    nxt = request.POST.get("next")
    return redirect(nxt) if nxt and nxt.startswith("/crm/") else _back(lead)


@role_required(*EDIT_ROLES)
@require_POST
def lead_won(request, pk):
    lead = get_lead(request, pk, edit=True)
    return _run(request, lead, services.mark_won, lead, request.user, request,
                ok="Marked as won. Well done!")


@role_required(*EDIT_ROLES)
def lead_lost(request, pk):
    lead = get_lead(request, pk, edit=True)
    form = f.LostForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        return _run(request, lead, services.mark_lost, lead, form.cleaned_data["reason"],
                    request.user, form.cleaned_data["note"], request, ok="Marked as lost.")
    return render(request, "crm/form.html", {"title": f"Mark {lead} as lost", "form": form,
                                             "back": lead.get_absolute_url()})


@role_required(*EDIT_ROLES)
@require_POST
def lead_restore(request, pk):
    lead = get_lead(request, pk, edit=True)
    return _run(request, lead, services.restore, lead, request.user, request, ok="Restored.")


@role_required(*EDIT_ROLES)
@require_POST
def lead_probability(request, pk):
    lead = get_lead(request, pk, edit=True)
    if request.POST.get("auto"):
        return _run(request, lead, services.restore_auto_probability, lead, request.user,
                    request, ok="Probability follows the stage again.")
    try:
        value = int(request.POST.get("probability", ""))
    except ValueError:
        messages.error(request, "Enter a whole number.")
        return _back(lead)
    return _run(request, lead, services.set_probability, lead, value, request.user, request,
                ok="Probability saved.")


@role_required(*EDIT_ROLES)
def lead_convert(request, pk):
    lead = get_lead(request, pk, edit=True)
    if lead.kind != Lead.LEAD or lead.status != "open":
        messages.error(request, "Only an open lead can be converted.")
        return _back(lead)
    matches = services.matching_partners(lead)
    dupes = services.find_duplicates(lead)
    initial = {"action": "link" if matches.exists() else "create",
               "partner": matches.first(), "team": lead.team, "user": lead.user or (
                   request.user if request.user.has_role("sales") else None)}
    form = f.ConvertForm(request.POST or None, company=request.company, initial=initial)
    form.fields["partner"].queryset = Partner.objects.for_company(request.company).filter(
        is_company=True, parent__isnull=True, is_vendor=False)
    form.fields["merge_with"].queryset = dupes
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            services.convert(lead, request.user, d["action"], partner=d.get("partner"),
                             team=d.get("team"), salesperson=d.get("user"),
                             merge_with=list(d.get("merge_with") or []), request=request)
        except CrmError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, f"{lead.number} is now an opportunity.")
            return _back(lead)
    return render(request, "crm/convert.html", {"lead": lead, "form": form,
                                                "matches": matches, "dupes": dupes})


@role_required(*EDIT_ROLES)
def lead_merge(request, pk=None):
    """Merge a record with its duplicates (``pk``), or the records ticked in
    a list (``ids``)."""
    if pk:
        lead = get_lead(request, pk, edit=True)
        candidates = [lead, *services.find_duplicates(lead)]
    else:
        ids = request.POST.getlist("ids") or request.GET.getlist("ids")
        candidates = list(visible_leads(request).filter(pk__in=ids).order_by("created_at"))
    candidates = [x for x in candidates if x.status == "open" and
                  can_edit_lead(request.user, x)]
    if request.method == "POST" and request.POST.get("confirm"):
        chosen = [x for x in candidates if str(x.pk) in request.POST.getlist("merge")]
        master = next((x for x in chosen if str(x.pk) == request.POST.get("master")), None)
        try:
            master = services.merge(chosen, request.user, master=master, request=request)
        except CrmError as e:
            messages.error(request, str(e))
        else:
            messages.success(request, f"Merged into {master.number}.")
            return _back(master)
    opps = [x for x in candidates if x.kind == Lead.OPPORTUNITY]
    default = min(opps or candidates, key=lambda x: (x.created_at, x.pk)) if candidates else None
    return render(request, "crm/merge.html", {"candidates": candidates, "default": default,
                                              "back": request.META.get("HTTP_REFERER",
                                                                       "/crm/leads/")})


@role_required(*EDIT_ROLES)
@require_POST
def lead_assign(request, pk):
    lead = get_lead(request, pk, edit=True)
    r = services.assign(lead, request.user, request, force=bool(request.POST.get("force")))
    if r:
        messages.success(request, f"Assigned by rule “{r}” to {lead.user or lead.team}.")
    else:
        messages.warning(request, "No assignment rule matches this record.")
    return _back(lead)


@role_required(*MANAGE_ROLES)
@require_POST
def assign_all(request):
    n = services.assign_unassigned(request.company, request.user)
    messages.success(request, f"{n} unassigned leads assigned.")
    return redirect("/crm/leads/?unassigned=1")


@role_required(*EDIT_ROLES)
@require_POST
def lead_plan(request, pk):
    lead = get_lead(request, pk, edit=True)
    plan = get_object_or_404(ActivityPlan, pk=request.POST.get("plan"), company=request.company)
    try:
        created = services.launch_plan(plan, request.user, lead=lead, request=request)
    except CrmError as e:
        messages.error(request, str(e))
    else:
        messages.success(request, f"{len(created)} activities planned from {plan}.")
    return _back(lead)


@role_required(*EDIT_ROLES)
@require_POST
def lead_quotation(request, pk):
    lead = get_lead(request, pk, edit=True)
    try:
        quotation = integrations.create_quotation(lead, request.user)
    except integrations.IntegrationUnavailable as e:
        messages.warning(request, str(e))
    except ValueError as e:
        messages.error(request, str(e))
    else:
        audit(request.user, "create", f"Quotation {quotation} created from {lead}",
              f"CRM-{lead.pk}", request=request)
        messages.success(request, f"Quotation {quotation} created.")
        return redirect(quotation.get_absolute_url())
    return _back(lead)


# ---------------------------------------------------------------------------
# CSV import
# ---------------------------------------------------------------------------
@role_required(*EDIT_ROLES)
def lead_import(request):
    if request.GET.get("template"):
        resp = HttpResponse(importers.template_csv(), content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="crm-leads-template.csv"'
        return resp
    state = request.session.get("crm_import")
    if request.method == "POST" and request.POST.get("confirm") and state:
        created = skipped = 0
        for row in state["rows"]:
            if row["errors"]:
                continue
            fields = importers.to_fields(row["data"])
            if state["skip_duplicates"]:
                probe = Lead(company=request.company, **{k: v for k, v in fields.items()
                                                       if k != "species"})
                if services.find_duplicates(probe).exists():
                    skipped += 1
                    continue
            services.create_lead(request.company, request.user, request, kind=state["kind"],
                                 **fields)
            created += 1
        request.session.pop("crm_import", None)
        audit(request.user, "import", f"Imported {created} leads from {state['filename']}",
              "CRM-IMPORT", request=request)
        messages.success(request, f"{created} records imported"
                         + (f", {skipped} skipped as duplicates." if skipped else "."))
        return redirect("crm:leads" if state["kind"] == Lead.LEAD else "crm:opportunities")
    form = f.ImportForm(request.POST or None, request.FILES or None)
    rows, errors = None, []
    if request.method == "POST" and form.is_valid():
        rows, errors = importers.parse(request.company, form.cleaned_data["file"])
        if rows is not None and not errors:
            request.session["crm_import"] = {
                "rows": rows, "kind": form.cleaned_data["kind"],
                "skip_duplicates": form.cleaned_data["skip_duplicates"],
                "filename": form.cleaned_data["file"].name}
    return render(request, "crm/import.html", {
        "form": form, "rows": rows, "errors": errors,
        "ok": sum(1 for r in rows or [] if not r["errors"]),
        "bad": sum(1 for r in rows or [] if r["errors"]), "columns": importers.TEMPLATE_HEADER})
