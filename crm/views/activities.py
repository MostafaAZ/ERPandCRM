"""Activities, the calendar and field-visit routes."""
import calendar as cal
from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Max
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from contacts.models import Partner
from core.access import role_required
from core.models import Region
from core.services import audit

from .. import forms as f
from .. import integrations, services
from ..access import (EDIT_ROLES, VIEW_ROLES, can_edit_activity, sees_all, visible_activities,
                      visible_leads)
from ..models import ActivityType, Campaign, VisitRoute
from ..services import CrmError


def _get(request, pk, edit=False):
    a = get_object_or_404(visible_activities(request).select_related(
        "activity_type", "user", "lead", "partner", "campaign", "product"), pk=pk)
    if edit and not can_edit_activity(request.user, a):
        raise PermissionDenied("Only the assignee or a sales manager can change this activity.")
    return a


def _user_filter(request, qs):
    uid = request.GET.get("user")
    if sees_all(request.user):
        if uid:
            qs = qs.filter(user_id=uid)
        elif request.GET.get("all") != "1" and request.user.has_role("sales"):
            qs = qs.filter(user=request.user)
    return qs


@role_required(*VIEW_ROLES)
def activity_list(request):
    today = timezone.localdate()
    qs = _user_filter(request, visible_activities(request)).select_related(
        "activity_type", "user", "lead", "partner")
    show = request.GET.get("show", "open")
    if request.GET.get("type"):
        qs = qs.filter(activity_type_id=request.GET["type"])
    groups = []
    if show == "done":
        page = Paginator(qs.filter(done=True).order_by("-done_at"), 50).get_page(
            request.GET.get("page"))
    else:
        page = None
        open_qs = qs.filter(done=False)
        for key, label, sub in [("overdue", "Overdue", open_qs.filter(due_date__lt=today)),
                                ("today", "Today", open_qs.filter(due_date=today)),
                                ("upcoming", "Upcoming", open_qs.filter(due_date__gt=today))]:
            if show in ("open", key):
                groups.append((key, label, list(sub[:200])))
    return render(request, "crm/activities.html", {
        "groups": groups, "page_obj": page, "show": show, "g": request.GET,
        "types": ActivityType.objects.filter(company=request.company, is_active=True),
        "users": request.company.users.filter(is_active=True).order_by("first_name")
        if sees_all(request.user) else [],
        "can_edit": request.user.has_role(*EDIT_ROLES)})


@role_required(*EDIT_ROLES)
def activity_edit(request, pk=None):
    obj = _get(request, pk, edit=True) if pk else None
    initial = {}
    if obj is None:
        g = request.GET
        initial["user"] = request.user
        if g.get("type"):
            t = ActivityType.objects.filter(company=request.company, pk=g["type"]).first()
            if t:
                initial.update(activity_type=t, summary=t.default_summary or t.name,
                               due_date=timezone.localdate() + timedelta(days=t.default_days))
        if g.get("lead"):
            lead = visible_leads(request).filter(pk=g["lead"]).first()
            if lead:
                initial.update(lead=lead, partner=lead.partner.commercial_partner
                               if lead.partner_id else None)
        if g.get("partner"):
            initial["partner"] = Partner.objects.for_company(request.company).filter(
                pk=g["partner"]).first()
        if g.get("campaign"):
            initial["campaign"] = Campaign.objects.filter(company=request.company,
                                                          pk=g["campaign"]).first()
        if g.get("date"):
            try:
                initial["due_date"] = date.fromisoformat(g["date"])
            except ValueError:
                pass
        for k in ("product", "lot_ref", "lot_expiry", "offered_qty"):
            if g.get(k):
                initial[k] = g[k]
    form = f.ActivityForm(request.POST or None, instance=obj, company=request.company,
                          initial=initial, leads=visible_leads(request))
    if not request.user.has_role("admin", "sales_manager"):
        form.fields["user"].queryset = form.fields["user"].queryset.filter(pk=request.user.pk) \
            if obj is None or obj.user_id == request.user.pk else form.fields["user"].queryset
    if request.method == "POST" and "delete" in request.POST and obj is not None:
        audit(request.user, "delete", f"Deleted activity {obj}", f"ACT-{obj.pk}",
              request=request)
        obj.delete()
        messages.success(request, "Activity deleted.")
        return redirect("crm:activities")
    if request.method == "POST" and form.is_valid():
        a = form.save(commit=False)
        new = obj is None
        if new:
            a.company, a.created_by = request.company, request.user
        if a.lead_id and not a.partner_id and a.lead.partner_id:
            a.partner = a.lead.partner.commercial_partner
        a.save()
        form.save_m2m()
        audit(request.user, "create" if new else "update",
              f"{'Planned' if new else 'Updated'} {a} for {a.user} on {a.due_date:%d %b %Y}",
              f"ACT-{a.pk}", request=request)
        if new and a.user_id != request.user.pk:
            from core.services import notify
            notify(a.user, f"New activity for you: {a.summary} ({a.due_date:%d %b})",
                   a.get_absolute_url(), email=False)
        messages.success(request, "Activity saved.")
        nxt = request.GET.get("next") or request.POST.get("next")
        if nxt and nxt.startswith("/crm/"):
            return redirect(nxt)
        return redirect(a.lead.get_absolute_url() if a.lead_id else
                        f"/crm/accounts/{a.partner_id}/" if a.partner_id else "/crm/activities/")
    lots = []
    if obj is not None and obj.is_offer and obj.product_id:
        lots = integrations.near_expiry_lots(request.company, obj.product, obj.account)
    return render(request, "crm/activity_form.html", {
        "form": form, "obj": obj, "lots": lots, "lot_url": integrations.lot_url(obj)
        if obj else "", "offer_type_ids": list(ActivityType.objects.filter(
            company=request.company, category=ActivityType.OFFER).values_list("pk", flat=True)),
        "inventory_ready": integrations.erp_available("inventory"),
        "samples": obj.samples.select_related("product") if obj else []})


@role_required(*EDIT_ROLES)
def activity_done(request, pk):
    a = _get(request, pk, edit=True)
    form = f.ActivityDoneForm(request.POST or None, company=request.company, initial={
        "outcome": a.outcome, "products_presented": a.products_presented.all(),
        "offer_outcome": a.offer_outcome or ("pending" if a.is_offer else ""),
        "next_type": a.activity_type.next_type,
        "next_date": timezone.localdate() + timedelta(
            days=(a.activity_type.next_type.default_days if a.activity_type.next_type else 7))})
    fs = f.sample_formset(request.company, request.POST or None, instance=a, prefix="samples")
    if request.method == "POST" and form.is_valid() and (not a.is_visit or fs.is_valid()):
        d = form.cleaned_data
        try:
            if not a.done:
                services.mark_done(a, request.user, d["outcome"], d.get("offer_outcome", ""),
                                   request)
            else:
                a.outcome = d["outcome"]
                if a.is_offer and d.get("offer_outcome"):
                    a.offer_outcome = d["offer_outcome"]
                a.save()
                audit(request.user, "update", f"Updated report of {a}", f"ACT-{a.pk}",
                      request=request)
        except CrmError as e:
            messages.error(request, str(e))
            return redirect(request.path)
        a.products_presented.set(d.get("products_presented") or [])
        if a.is_visit:
            fs.save()
        if d.get("next_type"):
            services.schedule(request.company, request.user, d["next_type"],
                              d.get("next_summary") or d["next_type"].default_summary
                              or f"Follow-up: {a.summary}", d.get("next_date"), a.user,
                              lead=a.lead, partner=a.partner, campaign=a.campaign,
                              request=request)
        messages.success(request, "Activity done." + (" Follow-up planned." if d.get(
            "next_type") else ""))
        nxt = request.GET.get("next")
        if nxt and nxt.startswith("/crm/"):
            return redirect(nxt)
        return redirect(a.lead.get_absolute_url() if a.lead_id else
                        f"/crm/accounts/{a.partner_id}/" if a.partner_id else "/crm/activities/")
    return render(request, "crm/activity_done.html", {"a": a, "form": form, "fs": fs})


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------
@role_required(*VIEW_ROLES)
def calendar_view(request):
    today = timezone.localdate()
    try:
        y, mth = map(int, request.GET.get("month", f"{today:%Y-%m}").split("-"))
        first = date(y, mth, 1)
    except ValueError:
        first = today.replace(day=1)
    weeks = cal.Calendar(firstweekday=5).monthdatescalendar(first.year, first.month)  # Sat
    start, end = weeks[0][0], weeks[-1][-1]
    qs = _user_filter(request, visible_activities(request)).filter(
        due_date__gte=start, due_date__lte=end).select_related("activity_type", "user",
                                                               "partner", "lead")
    by_day = {}
    for a in qs:
        by_day.setdefault(a.due_date, []).append(a)
    grid = [[{"date": d, "items": by_day.get(d, []), "other": d.month != first.month,
              "today": d == today} for d in w] for w in weeks]
    prev = (first - timedelta(days=1)).replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    return render(request, "crm/calendar.html", {
        "grid": grid, "first": first, "prev": prev, "next": nxt, "g": request.GET,
        "days": [cal.day_abbr[(5 + i) % 7] for i in range(7)],
        "users": request.company.users.filter(is_active=True).order_by("first_name")
        if sees_all(request.user) else []})


# ---------------------------------------------------------------------------
# Field-visit routes
# ---------------------------------------------------------------------------
def _routes(request):
    qs = VisitRoute.objects.filter(company=request.company).select_related("user", "region")
    if not request.user.has_role("admin", "sales_manager", "management", "gm"):
        qs = qs.filter(user=request.user)
    return qs


@role_required(*EDIT_ROLES)
def route_list(request):
    today = timezone.localdate()
    routes = _routes(request).annotate(last=Max("stops__route_order"))
    return render(request, "crm/routes.html", {
        "upcoming": routes.filter(date__gte=today).order_by("date")[:30],
        "past": routes.filter(date__lt=today)[:30]})


@role_required(*EDIT_ROLES)
def route_new(request):
    """Plan a day: choose the date and region, then tick the accounts due for
    a visit (or any other account)."""
    region = Region.objects.filter(pk=request.GET.get("region") or request.POST.get("region"),
                                   country=request.company.country).first()
    try:
        day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = timezone.localdate() + timedelta(days=1)
    form = f.RouteForm(request.POST or None, company=request.company, initial={
        "user": request.user, "date": day,
        "region": region})
    if not request.user.has_role("admin", "sales_manager"):
        form.fields["user"].queryset = form.fields["user"].queryset.filter(pk=request.user.pk)
    rep = request.user if request.user.has_role("sales") else None
    due = services.visit_due_accounts(request.company, rep, region)
    others = Partner.objects.for_company(request.company).filter(
        is_company=True, is_customer=True, is_active=True, parent__isnull=True)
    if region:
        others = others.filter(region=region)
    due_ids = {p.pk for p, _l, _i in due}
    others = others.exclude(pk__in=due_ids).order_by("name")[:100]
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        route, created = VisitRoute.objects.get_or_create(
            company=request.company, user=d["user"], date=d["date"],
            defaults={"region": d["region"], "start_point": d["start_point"],
                      "notes": d["notes"]})
        visit = ActivityType.objects.filter(company=request.company,
                                            category=ActivityType.VISIT, is_active=True).first()
        if visit is None:
            messages.error(request, "Create an activity type of category “Field visit” first.")
            return redirect("crm:routes")
        ids = request.POST.getlist("accounts")
        start = route.stops.count()
        for i, p in enumerate(Partner.objects.for_company(request.company).filter(pk__in=ids),
                              start=start + 1):
            services.schedule(request.company, request.user, visit, f"Visit {p.name}",
                              d["date"], d["user"], partner=p, request=request, route=route,
                              route_order=i)
        if ids:
            services.order_route(route)
        audit(request.user, "create" if created else "update",
              f"Visit route {route}: {len(ids)} stops added", f"ROUTE-{route.pk}",
              request=request)
        messages.success(request, f"Route saved with {route.stops.count()} visits.")
        return redirect(route.get_absolute_url())
    return render(request, "crm/route_new.html", {
        "form": form, "due": due, "others": others, "region": region,
        "regions": Region.objects.filter(country=request.company.country, is_active=True)})


@role_required(*EDIT_ROLES)
def route_detail(request, pk):
    route = get_object_or_404(_routes(request), pk=pk)
    stops = list(route.stops.select_related("partner", "partner__region", "partner__country",
                                            "activity_type", "lead", "user")
                 .order_by("route_order", "pk"))
    for s in stops:
        s.checkin_km = None
        if s.checkin_lat is not None and s.partner and s.partner.latitude is not None:
            s.checkin_km = round(services._dist((s.checkin_lat, s.checkin_lon),
                                                (s.partner.latitude, s.partner.longitude)), 1)
    return render(request, "crm/route_detail.html", {
        "route": route, "stops": stops, "km": services.route_distance(stops),
        "done_count": sum(1 for s in stops if s.done),
        "has_coords": any(s.partner and s.partner.latitude is not None for s in stops),
        "can_edit": route.user_id == request.user.pk or request.user.has_role(
            "admin", "sales_manager")})


@role_required(*EDIT_ROLES)
@require_POST
def route_action(request, pk):
    route = get_object_or_404(_routes(request), pk=pk)
    if route.user_id != request.user.pk and not request.user.has_role("admin", "sales_manager"):
        raise PermissionDenied
    action = request.POST.get("action")
    if action == "optimise":
        services.order_route(route)
        messages.success(request, "Stops ordered by distance from the first stop.")
    elif action in ("up", "down"):
        stops = list(route.stops.order_by("route_order", "pk"))
        i = next((n for n, s in enumerate(stops) if str(s.pk) == request.POST.get("stop")),
                 None)
        j = None if i is None else (i - 1 if action == "up" else i + 1)
        if i is not None and 0 <= j < len(stops):
            stops[i], stops[j] = stops[j], stops[i]
            for n, s in enumerate(stops, start=1):
                if s.route_order != n:
                    s.route_order = n
                    s.save(update_fields=["route_order"])
    elif action == "remove":
        stop = route.stops.filter(pk=request.POST.get("stop"), done=False).first()
        if stop:
            stop.delete()
    audit(request.user, "update", f"Route {route}: {action}", f"ROUTE-{route.pk}",
          request=request)
    return redirect(route.get_absolute_url())


# ---------------------------------------------------------------------------
# Quick log: record a visit, call or note in two taps
# ---------------------------------------------------------------------------
LOG_KINDS = {"visit": (ActivityType.VISIT, "Visit", "bi-geo"),
             "call": (ActivityType.CALL, "Call", "bi-telephone-outbound"),
             "note": (ActivityType.TASK, "Note", "bi-journal-text")}


def _safe_next(value, default):
    return value if value and value.startswith("/crm/") and not value.startswith("//") \
        else default


@role_required(*EDIT_ROLES)
def quick_log(request):
    """One text box: what happened. The account and lead come from the link.
    If the user has an open activity of that kind on the same account due
    today or earlier, it is completed instead of adding a new one."""
    from ..record import first_type

    src = request.POST if request.method == "POST" else request.GET
    kind = src.get("kind") if src.get("kind") in LOG_KINDS else "visit"
    category, label, icon = LOG_KINDS[kind]
    lead = None
    if src.get("lead"):
        lead = get_object_or_404(visible_leads(request), pk=src["lead"])
    partner = None
    if src.get("partner"):
        partner = get_object_or_404(Partner.objects.for_company(request.company),
                                    pk=src["partner"])
    elif lead and lead.partner_id:
        partner = lead.partner.commercial_partner
    back = _safe_next(src.get("next"), lead.get_absolute_url() if lead else
                      f"/crm/accounts/{partner.pk}/" if partner else "/crm/my/")
    atype = first_type(request.company, category)
    today = timezone.localdate()
    form = f.QuickLogForm(request.POST or None, initial={"follow_up": None})
    if request.method == "POST" and atype is None:
        messages.error(request, f"No “{label}” activity type is set up. A sales manager can "
                                "add one under CRM settings → Activity types.")
    elif request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        open_qs = visible_activities(request).filter(
            user=request.user, done=False, activity_type__category=category,
            due_date__lte=today)
        if lead:
            open_qs = open_qs.filter(lead=lead)
        elif partner:
            open_qs = open_qs.filter(partner=partner)
        act = open_qs.order_by("due_date", "pk").first() if (lead or partner) else None
        if act is None:
            act = services.schedule(request.company, request.user, atype,
                                    d["summary"] or f"{label}"
                                    + (f" – {partner.name}" if partner else ""),
                                    today, request.user, lead=lead, partner=partner,
                                    request=request)
        services.mark_done(act, request.user, d["outcome"], request=request)
        if d.get("follow_up"):
            call = first_type(request.company, ActivityType.CALL) or atype
            services.schedule(request.company, request.user, call,
                              f"Follow-up: {act.summary}", d["follow_up"], request.user,
                              lead=lead, partner=partner, request=request)
        messages.success(request, f"{label} logged." + (" Follow-up planned." if d.get(
            "follow_up") else ""))
        return redirect(back)
    return render(request, "crm/quick_log.html", {
        "form": form, "kind": kind, "label": label, "icon": icon, "kinds": LOG_KINDS,
        "lead": lead, "partner": partner, "back": back, "atype": atype,
        "next": src.get("next", "")})


@role_required(*EDIT_ROLES)
@require_POST
def stop_checkin(request, pk):
    """Check in at a route stop: the time, and the phone's position if sent."""
    from decimal import Decimal, InvalidOperation

    a = _get(request, pk, edit=True)
    if not a.done and a.checked_in_at is None:
        a.checked_in_at = timezone.now()
        try:
            lat, lon = Decimal(request.POST.get("lat", "")), Decimal(request.POST.get("lon", ""))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                a.checkin_lat, a.checkin_lon = round(lat, 6), round(lon, 6)
        except (InvalidOperation, ValueError):
            pass
        a.save(update_fields=["checked_in_at", "checkin_lat", "checkin_lon"])
        audit(request.user, "checkin", f"Checked in: {a}", f"ACT-{a.pk}", request=request)
        messages.success(request, f"Checked in at {a.account or a.summary}.")
    return redirect(_safe_next(request.POST.get("next"),
                               a.route.get_absolute_url() if a.route_id else
                               a.get_absolute_url()))
