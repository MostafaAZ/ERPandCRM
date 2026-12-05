"""Reports, the CRM briefing and the rep's home page."""
import json
from datetime import timedelta
from decimal import Decimal

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from core.access import role_required
from core.reminders import for_user

from .. import briefing as brief
from .. import reports
from ..access import (BRIEFING_ROLES, EDIT_ROLES, REPORT_ROLES, VIEW_ROLES, sees_all,
                      visible_leads)
from ..models import Activity, Lead, SalesTarget, SalesTeam, VisitRoute
from .common import export_response
from .config import achievement, month_start


def _chart_data(charts):
    """Charts as plain JSON values (Decimals become numbers) for ``json_script``."""
    return json.loads(json.dumps(charts, default=float))


@role_required(*REPORT_ROLES)
def report_hub(request):
    return render(request, "crm/reports.html", {
        "reports": reports.REPORTS, "can_brief": request.user.has_role(*BRIEFING_ROLES)})


@role_required(*REPORT_ROLES)
def report(request, key):
    if key not in reports.REPORTS:
        raise Http404
    f = reports.Filters(request.company, request.GET, visible_leads(request))
    if not sees_all(request.user):
        f.user = str(request.user.pk)  # reps see their own figures
    data = reports.build(key, f)
    resp = export_response(request, data["title"], data["kpis"], data["tables"], f.describe())
    if resp:
        return resp
    c = request.company
    return render(request, "crm/report.html", {
        "key": key, "data": data, "f": f, "charts_json": _chart_data(data["charts"]),
        "teams": SalesTeam.objects.filter(company=c),
        "users": c.users.filter(is_active=True).order_by("first_name") if sees_all(
            request.user) else [],
        "reports": reports.REPORTS, "query": request.GET.urlencode()})


@role_required(*BRIEFING_ROLES)
def briefing(request):
    data = brief.build(request.company, visible_leads(request))
    analysis = [c["analysis"] for c in data["charts"]]
    resp = export_response(request, "CRM briefing", data["kpis"], [], "last 90 days",
                           analysis=analysis)
    if resp:
        return resp
    return render(request, "crm/briefing.html", {"data": data,
                                                 "charts_json": _chart_data(data["charts"])})


def _greeting():
    h = timezone.localtime().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


@role_required(*VIEW_ROLES)
def home(request):
    """My CRM: today's work, my pipeline and my target."""
    today = timezone.localdate()
    u, c = request.user, request.company
    mine = Activity.objects.filter(company=c, user=u, done=False).select_related(
        "activity_type", "partner", "partner__country", "lead", "lead__partner")
    route = VisitRoute.objects.filter(company=c, user=u, date=today).first()
    stops = list(route.stops.select_related("activity_type", "partner", "partner__country")
                 .order_by("route_order", "pk")) if route else []
    stop_ids = {s.pk for s in stops}
    leads = visible_leads(request)
    if not sees_all(u):
        my_leads = leads.filter(user=u)
    else:
        my_leads = leads if not u.has_role("sales") else leads.filter(user=u)
    opps = my_leads.filter(kind=Lead.OPPORTUNITY).open()
    month = month_start()
    target_rows = []
    for t in SalesTarget.objects.filter(company=c, month=month).filter(
            user=u).select_related("team") or []:
        a = achievement(c, t.team, u, month)
        target_rows.append((t, a, reports.pct(a["revenue"], t.revenue)))
    rems = [r for r in for_user(u, c) if r.kind.startswith("crm")][:4]
    return render(request, "crm/home.html", {
        "route": route, "stops": stops,
        "stops_done": sum(1 for s in stops if s.done),
        "overdue": mine.filter(due_date__lt=today)[:15],
        "today_acts": [a for a in mine.filter(due_date=today) if a.pk not in stop_ids],
        "overdue_count": mine.filter(due_date__lt=today).count(),
        "today_count": mine.filter(due_date=today).count(),
        "can_edit": u.has_role(*EDIT_ROLES), "greeting": _greeting(),
        "week": mine.filter(due_date__gt=today, due_date__lte=today + timedelta(days=7))[:15],
        "opps_count": opps.count(),
        "opps_value": sum((x.expected_revenue for x in opps), Decimal(0)),
        "weighted": sum((x.weighted_revenue for x in opps), Decimal(0)),
        "closing": opps.filter(expected_close__lte=today + timedelta(days=30)).order_by(
            "expected_close")[:10],
        "new_leads": my_leads.filter(kind=Lead.LEAD).open()[:10] if not sees_all(u) else
        leads.filter(kind=Lead.LEAD, user__isnull=True).open()[:10],
        "targets": target_rows, "reminders": rems, "month": month,
        "won_month": my_leads.filter(won_at__date__gte=month).count()})
