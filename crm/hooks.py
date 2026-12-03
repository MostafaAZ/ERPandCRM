"""How the CRM plugs into the shell: role, business rules, menu, search,
dashboard tasks, reminders, daily job and demo data."""
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from core import registry
from core.registry import NavItem, ReminderSpec, SearchResult, Task
from core.rules import rule_int

from .access import (BRIEFING_ROLES, CAMPAIGN_ROLES, EDIT_ROLES, MANAGE_ROLES, REPORT_ROLES,
                     VIEW_ROLES, lead_scope, sees_all)

registry.register_role("marketing", "Marketing Officer",
                       "Campaigns, segments and target lists; reads the pipeline.", order=65)

for key, name, default, unit, lo, hi, desc in [
    ("crm_offer_followup_days", "Near-expiry offer follow-up", 5, "days", 1, 60,
     "A near-expiry offer still waiting for the customer's answer after this many days "
     "raises a follow-up reminder."),
    ("crm_lapsed_customer_days", "Lapsed customer", 90, "days", 30, 365,
     "A regular customer who has not bought for this long is reported as lapsed."),
    ("crm_lapsed_min_orders", "Regular customer: orders per year", 4, "orders", 1, 52,
     "A customer with at least this many orders in the last 12 months counts as regular "
     "for lapsed-customer detection."),
    ("crm_stale_opportunity_days", "Opportunity without activity", 21, "days", 3, 180,
     "An open opportunity with no planned activity and no change for this long is "
     "reported to the sales manager."),
    ("crm_visit_interval_days", "Field visit interval", 30, "days", 7, 365,
     "Customers should be visited at least this often unless their account says "
     "otherwise."),
    ("crm_score_hot", "Hot lead score", 70, "points", 1, 100,
     "Leads scoring at least this are shown as hot."),
    ("crm_score_warm", "Warm lead score", 40, "points", 1, 100,
     "Leads scoring at least this (and below hot) are shown as warm."),
    ("crm_campaign_alert_days", "Campaign ending alert", 7, "days", 1, 60,
     "Warn the campaign owner this long before a running campaign ends with accounts "
     "still to contact."),
]:
    registry.register_rule(key, name, default, unit, lo, hi, desc, module="crm")


def _overdue_badge(request):
    from .models import Activity
    return Activity.objects.filter(company=request.company, user=request.user, done=False,
                                   due_date__lt=timezone.localdate()).count()


registry.register_nav("crm", "CRM", "bi-funnel", order=15, items=[
    NavItem("My CRM", "crm:home", roles=VIEW_ROLES, order=0),
    NavItem("Pipeline", "crm:pipeline", roles=VIEW_ROLES, order=10),
    NavItem("Leads", "crm:leads", roles=VIEW_ROLES, order=20),
    NavItem("Opportunities", "crm:opportunities", roles=VIEW_ROLES, order=25),
    NavItem("Accounts", "crm:accounts", roles=VIEW_ROLES, order=30),
    NavItem("Activities", "crm:activities", roles=VIEW_ROLES, badge=_overdue_badge, order=40),
    NavItem("Calendar", "crm:calendar", roles=VIEW_ROLES, order=45),
    NavItem("Visit routes", "crm:routes", roles=EDIT_ROLES, order=50),
    NavItem("Campaigns", "crm:campaigns", roles=VIEW_ROLES, order=60),
    NavItem("Segments", "crm:segments", roles=CAMPAIGN_ROLES, order=65),
    NavItem("Sales teams", "crm:teams", roles=VIEW_ROLES, order=70),
    NavItem("Reports", "crm:reports", roles=REPORT_ROLES, order=80),
    NavItem("CRM briefing", "crm:briefing", roles=BRIEFING_ROLES, order=85),
    NavItem("CRM settings", "crm:settings", roles=MANAGE_ROLES, order=90),
])


@registry.register_search
def search_crm(request, q):
    from .access import visible_leads
    from .models import Campaign

    if not request.user.has_role(*VIEW_ROLES):
        return []
    out = []
    leads = visible_leads(request).filter(
        Q(name__icontains=q) | Q(number__icontains=q) | Q(company_name__icontains=q) |
        Q(contact_name__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q) |
        Q(partner__name__icontains=q))[:20]
    for x in leads:
        out.append(SearchResult("Leads and opportunities", f"{x.number} {x.name}",
                                x.get_absolute_url(),
                                f"{x.get_kind_display()} · {x.display_company} · {x.status}"))
    for c in Campaign.objects.for_company(request.company).filter(name__icontains=q)[:10]:
        out.append(SearchResult("Campaigns", c.name, c.get_absolute_url(),
                                c.get_status_display()))
    return out


@registry.register_tasks
def crm_tasks(request):
    from .access import visible_leads
    from .models import Activity, Lead

    if not request.user.has_role(*VIEW_ROLES):
        return []
    today = timezone.localdate()
    mine = Activity.objects.filter(company=request.company, user=request.user, done=False)
    out = [Task("Overdue CRM activities", mine.filter(due_date__lt=today).count(),
                "/crm/activities/?show=overdue", "bi-exclamation-circle"),
           Task("CRM activities due today", mine.filter(due_date=today).count(),
                "/crm/activities/?show=today", "bi-calendar-check")]
    if request.user.has_role(*EDIT_ROLES):
        new = visible_leads(request).filter(kind=Lead.LEAD).open().filter(
            Q(user=request.user) | Q(user__isnull=True))
        out.append(Task("Leads to qualify", new.count(), "/crm/leads/?mine=1",
                        "bi-funnel"))
    if request.user.has_role(*MANAGE_ROLES):
        n = Lead.objects.filter(company=request.company, user__isnull=True).open().count()
        out.append(Task("Unassigned leads", n, "/crm/leads/?unassigned=1", "bi-person-plus"))
    return out


# ---------------------------------------------------------------------------
# Reminders (four parts: what the data shows, impact, recommendation, basis)
# ---------------------------------------------------------------------------
@registry.register_reminders
def offer_followup_reminders(company):
    from .models import Activity

    days = rule_int("crm_offer_followup_days", company)
    today = timezone.localdate()
    out = []
    for a in Activity.objects.filter(
            company=company, done=True, activity_type__category="offer",
            offer_outcome=Activity.PENDING,
            done_at__date__lte=today - timedelta(days=days)).select_related(
            "partner", "product", "user"):
        waited = (today - timezone.localtime(a.done_at).date()).days
        left = (a.lot_expiry - today).days if a.lot_expiry else None
        lot = f"lot {a.lot_ref}" if a.lot_ref else "the lot"
        out.append(ReminderSpec(
            key=f"crm-offer-{a.pk}", kind="crm-follow-up", roles=["sales_manager"],
            users=[a.user_id],
            title=f"Follow up {a.account} on the {a.product.name if a.product else ''} offer",
            explain=f"{a.user} offered {a.account} "
                    f"{f'{a.offered_qty:g} of ' if a.offered_qty else ''}"
                    f"{a.product.name if a.product else 'a product'} ({lot}"
                    f"{f', {left} days before expiry' if left is not None else ''}) "
                    f"{waited} days ago and has no answer yet.",
            impact="Each day without an answer uses up shelf life. If the lot is not sold "
                   "before its minimum shelf life at sale it has to be written off, which "
                   "turns recoverable stock into a loss.",
            recommendation=f"Call {a.account} today and record the answer on the offer. If "
                           "the answer is no, offer the lot to the next customer.",
            basis=f"Near-expiry offer follow-up: {days} days (business rule); offer date"
                  f"{' and lot expiry date' if a.lot_expiry else ''}.",
            url=a.get_absolute_url(), action_label="Open the offer",
            priority="high" if left is not None and left < 90 else "medium"))
    return out


@registry.register_reminders
def lapsed_customer_reminders(company):
    from .integrations import lapsed_customers

    lapsed = lapsed_customers(company)
    if not lapsed:
        return []
    days = rule_int("crm_lapsed_customer_days", company)
    n = len(lapsed)
    listed = "; ".join(f"{p.name} (last order {s['last_order_date']:%d %b %Y}, {since} days "
                       f"ago)" for p, s, since in lapsed[:8])
    return [ReminderSpec(
        key="crm-lapsed-customers", kind="crm-follow-up", roles=["sales", "sales_manager"],
        title=f"{n} regular customer{'s have' if n > 1 else ' has'} stopped buying",
        explain=f"These customers ordered regularly in the last year but not in the last "
                f"{days} days: {listed}.",
        impact="A lost regular account lowers the sales the field team counts on, and the "
               "stock bought for it moves towards expiry.",
        recommendation="Visit or call them this week: find out whether they changed "
                       "supplier, cut stock or have a complaint, and plan the next step on "
                       "the account.",
        basis=f"Lapsed customer: {days} days (business rule); regular customer: at least "
              f"{rule_int('crm_lapsed_min_orders', company)} orders in 12 months; purchase "
              f"history from {'the ERP' if lapsed[0][1].get('source') == 'erp' else 'won CRM opportunities (until the ERP is merged)'}.",
        url="/crm/reports/lapsed/", action_label="Open lapsed customers", priority="medium")]


@registry.register_reminders
def overdue_activity_reminders(company):
    """One reminder per rep with overdue activities, for the sales manager.
    Reps see their own in their dashboard tasks (see FOUNDATION_REQUESTS 1)."""
    from django.db.models import Count, Min

    from .models import Activity

    today = timezone.localdate()
    rows = (Activity.objects.filter(company=company, done=False, due_date__lt=today)
            .values("user", "user__first_name", "user__last_name", "user__email")
            .annotate(n=Count("pk"), oldest=Min("due_date")))
    out = []
    for r in rows:
        name = f"{r['user__first_name']} {r['user__last_name']}".strip() or r["user__email"]
        late = (today - r["oldest"]).days
        out.append(ReminderSpec(
            key=f"crm-overdue-{r['user']}", kind="crm-activities", roles=["sales_manager"],
            title=f"{name} has {r['n']} overdue CRM activit{'ies' if r['n'] > 1 else 'y'}",
            explain=f"{r['n']} calls, visits or tasks assigned to {name} are past their due "
                    f"date; the oldest is {late} days late.",
            impact="Late follow-ups lose deals to competitors and leave customers without "
                   "the visits they expect, which lowers conversion and repeat orders.",
            recommendation=f"Review {name}'s list with them: reschedule what is still "
                           "useful, reassign what they cannot do, and close the rest.",
            basis="Activity due dates compared with today.",
            url=f"/crm/activities/?show=overdue&user={r['user']}", action_label="Open the list",
            priority="high" if late > 7 else "medium"))
    return out


@registry.register_reminders
def stale_opportunity_reminders(company):
    from .models import Activity, Lead

    days = rule_int("crm_stale_opportunity_days", company)
    cutoff = timezone.now() - timedelta(days=days)
    planned = Activity.objects.filter(company=company, done=False).values("lead_id")
    stale = (Lead.objects.filter(company=company, kind=Lead.OPPORTUNITY, updated_at__lt=cutoff)
             .open().exclude(pk__in=planned).select_related("user"))
    stale = list(stale[:50])
    if not stale:
        return []
    value = sum(x.expected_revenue for x in stale)
    listed = "; ".join(f"{x.number} {x.name} ({x.user or 'unassigned'})" for x in stale[:8])
    return [ReminderSpec(
        key="crm-stale-opportunities", kind="crm-pipeline", roles=["sales_manager"],
        title=f"{len(stale)} open opportunit{'ies have' if len(stale) > 1 else 'y has'} no "
              f"next step",
        explain=f"No activity is planned and nothing changed for {days} days on: {listed}. "
                f"Expected revenue: {value:,.2f} {company.currency.code}.",
        impact="Opportunities without a next step rarely close; the forecast overstates "
               "what the team will win.",
        recommendation="Ask each owner to plan the next call or visit, or mark the "
                       "opportunity lost with its reason so the forecast stays honest.",
        basis=f"Opportunity without activity: {days} days (business rule).",
        url="/crm/opportunities/?stale=1", action_label="Open the opportunities",
        priority="medium")]


@registry.register_reminders
def campaign_reminders(company):
    from .models import Campaign, CampaignTarget

    days = rule_int("crm_campaign_alert_days", company)
    today = timezone.localdate()
    out = []
    for c in Campaign.objects.filter(company=company, status=Campaign.ACTIVE,
                                     end_date__gte=today,
                                     end_date__lte=today + timedelta(days=days)):
        todo = c.targets.filter(status=CampaignTarget.TO_CONTACT).count()
        if not todo:
            continue
        left = (c.end_date - today).days
        out.append(ReminderSpec(
            key=f"crm-campaign-{c.pk}", kind="crm-campaign",
            roles=["marketing", "sales_manager"],
            title=f"{c.name} ends in {left} days with {todo} accounts not contacted",
            explain=f"The campaign runs until {c.end_date:%d %b %Y}; {todo} of "
                    f"{c.targets.count()} target accounts have not been contacted.",
            impact="Accounts not reached during the season buy elsewhere or skip "
                   "vaccination, and the campaign's revenue target is missed.",
            recommendation="Plan calls for the remaining accounts now (Campaign → targets "
                           "→ plan an activity for each) or extend the campaign.",
            basis=f"Campaign end date and the {days}-day campaign alert rule.",
            url=c.get_absolute_url(), action_label="Open the campaign",
            priority="high" if left <= 2 else "medium"))
    return out


@registry.register_daily_job
def crm_daily(company):
    """Tell each rep about their overdue activities, and refresh account
    statuses from purchase history."""
    from django.db.models import Count

    from core.models import User
    from core.services import notify

    from .integrations import lapsed_customers
    from .models import AccountProfile, Activity

    today = timezone.localdate()
    for row in (Activity.objects.filter(company=company, done=False, due_date__lt=today)
                .values("user").annotate(n=Count("pk"))):
        user = User.objects.filter(pk=row["user"], is_active=True).first()
        if user:
            notify(user, f"You have {row['n']} overdue CRM activit"
                         f"{'ies' if row['n'] > 1 else 'y'}.",
                   "/crm/activities/?show=overdue", level="warning", email=False)
    lapsed_ids = {p.pk for p, _s, _d in lapsed_customers(company)}
    AccountProfile.objects.filter(company=company, partner_id__in=lapsed_ids,
                                  status=AccountProfile.ACTIVE).update(
        status=AccountProfile.LAPSED)
    # A lapsed customer that has bought again (e.g. an ERP sales order) is
    # active again.
    from .integrations import customer_sales_summary

    days = rule_int("crm_lapsed_customer_days", company)
    for profile in AccountProfile.objects.filter(company=company,
                                                 status=AccountProfile.LAPSED).exclude(
            partner_id__in=lapsed_ids).select_related("partner"):
        last = customer_sales_summary(company, profile.partner).get("last_order_date")
        if last is not None and (today - last).days < days:
            profile.status = AccountProfile.ACTIVE
            profile.save(update_fields=["status"])


def _seed(company, stdout):
    from .seed import seed
    seed(company, stdout)


registry.register_seed(_seed, order=50)

__all__ = ["sees_all", "lead_scope"]
