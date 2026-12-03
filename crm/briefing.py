"""The CRM section of the executive briefing.

Each section has KPIs and charts; each chart has a headline that states the
finding and an analysis in four steps: what it shows, its impact on the
company and its KPIs, the recommendation, and what the recommendation is
based on (Theis UC-54). Sections are shaped so they can move under a shared
briefing page (see docs/crm/FOUNDATION_REQUESTS.md, request 2).
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from core.rules import rule_int

from . import reports
from .integrations import lapsed_customers
from .models import Activity, Campaign, Lead


def _m(v, cur):
    return f"{Decimal(v or 0):,.0f} {cur}"


def build(company, leads):
    """``leads``: the lead queryset the reader may see. Returns
    {"kpis", "charts": [chart + "analysis"], "findings", "actions"}."""
    cur = company.currency.code
    today = timezone.localdate()
    f = reports.Filters(company, {}, leads)
    f.start = today - timedelta(days=90)
    opps = list(leads.filter(kind=Lead.OPPORTUNITY).open().select_related("stage", "user"))
    pipeline_v = sum((x.expected_revenue for x in opps), Decimal(0))
    weighted = sum((x.weighted_revenue for x in opps), Decimal(0))
    closed = leads.filter(won_at__date__gte=f.start) | leads.filter(
        lost_at__date__gte=f.start, merged_into__isnull=True)
    won = [x for x in closed if x.is_won]
    lost = [x for x in closed if x.status == "lost"]
    win_rate = reports.pct(len(won), len(won) + len(lost))
    won_v = sum((x.expected_revenue for x in won), Decimal(0))
    overdue_close = [x for x in opps if x.is_overdue_close()]
    overdue_acts = Activity.objects.filter(company=company, done=False,
                                           due_date__lt=today).count()
    lapsed = lapsed_customers(company)
    lapsed_v = sum((s.get("revenue_12m", 0) for _p, s, _d in lapsed), Decimal(0))
    running = Campaign.objects.filter(company=company, status=Campaign.ACTIVE)

    kpis = [("Open pipeline", _m(pipeline_v, cur)), ("Weighted forecast", _m(weighted, cur)),
            ("Won, last 90 days", _m(won_v, cur)), ("Win rate, last 90 days", f"{win_rate}%"),
            ("Lapsed regular customers", len(lapsed)),
            ("Overdue CRM activities", overdue_acts)]

    charts = []
    fc = reports.forecast(f)
    c = fc["charts"][0]
    next3 = sum(c["datasets"][1]["data"][:3])
    late_v = sum((x.expected_revenue for x in overdue_close), Decimal(0))
    c["analysis"] = {
        "headline": f"{_m(next3, cur)} is likely to close in the next three months",
        "explain": f"Open opportunities are worth {_m(pipeline_v, cur)}; weighted by their "
                   f"probability, {_m(weighted, cur)}. {len(overdue_close)} opportunities "
                   f"worth {_m(late_v, cur)} are past their expected close date.",
        "impact": "Opportunities past their close date inflate the forecast that purchase "
                  "planning and cash planning rely on.",
        "recommendation": "Ask each team to update or close the overdue opportunities "
                          "this week, so the forecast can be used for purchasing.",
        "basis": "Expected revenue × probability of each open opportunity, grouped by "
                 "expected close month."}
    charts.append(c)

    wl = reports.winloss(f)
    c = wl["charts"][0]
    top = max(zip(c["labels"], c["datasets"][0]["data"]), key=lambda x: x[1], default=None)
    c["analysis"] = {
        "headline": (f"“{top[0]}” is the main reason deals are lost" if top
                     else "No deals were lost in the last 90 days"),
        "explain": f"In the last 90 days {len(won)} deals were won and {len(lost)} lost "
                   f"(win rate {win_rate}%)."
                   + (f" {top[1]} of the lost deals give “{top[0]}”." if top else ""),
        "impact": "Each lost reason points at a fixable cause: price, availability, "
                  "competition or budget timing. Repeated reasons cost the same revenue "
                  "every season.",
        "recommendation": ("Review the price and availability of the products behind "
                           f"“{top[0]}” with sales and procurement." if top else
                           "Keep recording lost reasons so the pattern stays visible."),
        "basis": "Opportunities won or lost in the last 90 days and their lost reasons."}
    charts.append(c)

    ar = reports.activities(f)
    c = ar["charts"][0]
    c["analysis"] = {
        "headline": f"{overdue_acts} customer activities are overdue",
        "explain": "Done, planned and overdue calls, visits and offers per rep in the last "
                   "90 days.",
        "impact": "Overdue follow-ups and missed visits are where competitors win accounts; "
                  "they also leave near-expiry offers unanswered until the stock expires.",
        "recommendation": "Sales managers should review the reps with the most overdue "
                          "activities in the weekly meeting.",
        "basis": f"Activity due dates; field visit interval "
                 f"{rule_int('crm_visit_interval_days', company)} days (business rule)."}
    charts.append(c)

    findings = [c["analysis"]["headline"] for c in charts]
    if lapsed:
        findings.append(f"{len(lapsed)} regular customer{'s' if len(lapsed) > 1 else ''} "
                        f"stopped buying "
                        f"({_m(lapsed_v, cur)} in their last 12 months)")
    actions = [charts[0]["analysis"]["recommendation"]]
    if lapsed:
        actions.append(f"Visit {', '.join(p.name for p, _s, _d in lapsed[:3])} this week to "
                       "find out why they stopped buying.")
    if running.exists():
        actions.append(f"Check the reach of the running campaign{'s' if running.count() > 1 else ''}: "
                       + ", ".join(x.name for x in running[:3]) + ".")
    return {"kpis": kpis, "charts": charts, "findings": findings[:4], "actions": actions[:3],
            "won_total": leads.filter(won_at__isnull=False).aggregate(
                s=Sum("expected_revenue"))["s"] or 0}
