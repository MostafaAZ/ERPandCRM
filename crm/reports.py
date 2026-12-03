"""CRM reports. Each report returns the same structure, so one template
shows it and one exporter writes it to PDF and Excel:

    {"title", "intro", "kpis": [(label, value)], "charts": [chart],
     "tables": [{"title", "headers", "rows"}]}

    chart = {"id", "type": "bar"|"line"|"doughnut", "title", "labels",
             "datasets": [{"label", "data"}], "money": bool}
"""
from collections import OrderedDict, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone

from .models import Activity, ActivityType, Lead, SalesTarget, Stage

REPORTS = OrderedDict([
    ("pipeline", ("Pipeline analysis", "Open opportunities by stage, team, rep and source.")),
    ("winloss", ("Win / loss", "Deals closed in the period: won against lost, and why deals "
                               "were lost.")),
    ("forecast", ("Expected revenue forecast", "Open opportunities by expected close month, "
                                               "weighted by probability.")),
    ("activities", ("Activities per rep", "Calls, visits and offers done, planned and "
                                          "overdue.")),
    ("conversion", ("Conversion rates", "From lead to opportunity to won, by team, source and "
                                        "campaign.")),
    ("lapsed", ("Lapsed customers", "Regular customers who stopped buying.")),
    ("targets", ("Targets and achievement", "Monthly targets against won revenue, deals and "
                                            "visits.")),
])


class Filters:
    def __init__(self, company, get, leads):
        today = timezone.localdate()
        self.company = company
        self.leads = leads  # the visible queryset
        try:
            self.start = date.fromisoformat(get.get("start", ""))
        except ValueError:
            self.start = today - timedelta(days=180)
        try:
            self.end = date.fromisoformat(get.get("end", ""))
        except ValueError:
            self.end = today
        self.team = get.get("team") or ""
        self.user = get.get("user") or ""

    def scoped(self, qs):
        """Narrow a lead queryset to the chosen team and rep."""
        if self.team:
            qs = qs.filter(team_id=self.team)
        if self.user:
            qs = qs.filter(user_id=self.user)
        return qs

    def describe(self):
        from core.models import User

        from .models import SalesTeam
        parts = [f"{self.start:%d %b %Y} – {self.end:%d %b %Y}"]
        if self.team:
            parts.append(f"team {SalesTeam.objects.filter(pk=self.team).first()}")
        if self.user:
            parts.append(f"rep {User.objects.filter(pk=self.user).first()}")
        return ", ".join(parts)


def money(v):
    return f"{Decimal(v or 0):,.2f}"


def pct(a, b):
    return round(100 * a / b) if b else 0


def _name(u):
    return str(u) if u else "Unassigned"


def pipeline(f):
    qs = f.scoped(f.leads.filter(kind=Lead.OPPORTUNITY).open()).select_related(
        "stage", "team", "user")
    rows = list(qs)
    total = sum((x.expected_revenue for x in rows), Decimal(0))
    weighted = sum((x.weighted_revenue for x in rows), Decimal(0))
    by_stage = OrderedDict()
    for s in Stage.objects.filter(company=f.company, is_won=False).order_by("sequence"):
        by_stage.setdefault(s.name, [0, Decimal(0)])
    for x in rows:
        k = by_stage.setdefault(x.stage.name if x.stage else "No stage", [0, Decimal(0)])
        k[0] += 1
        k[1] += x.expected_revenue
    by_rep, by_source = defaultdict(lambda: [0, Decimal(0), Decimal(0)]), defaultdict(
        lambda: [0, Decimal(0)])
    for x in rows:
        r = by_rep[_name(x.user)]
        r[0] += 1
        r[1] += x.expected_revenue
        r[2] += x.weighted_revenue
        s = by_source[x.get_source_display()]
        s[0] += 1
        s[1] += x.expected_revenue
    overdue = [x for x in rows if x.is_overdue_close()]
    return {
        "kpis": [("Open opportunities", len(rows)), ("Expected revenue", money(total)),
                 ("Weighted revenue", money(weighted)),
                 ("Average deal", money(total / len(rows)) if rows else "0.00"),
                 ("Past expected close", len(overdue))],
        "charts": [{"id": "stage", "type": "bar", "title": "Expected revenue by stage",
                    "labels": list(by_stage), "money": True,
                    "datasets": [{"label": "Expected revenue",
                                  "data": [float(v[1]) for v in by_stage.values()]}]},
                   {"id": "rep", "type": "bar", "title": "Pipeline by rep",
                    "labels": list(by_rep), "money": True,
                    "datasets": [{"label": "Expected", "data": [float(v[1]) for v in
                                                                by_rep.values()]},
                                 {"label": "Weighted", "data": [float(v[2]) for v in
                                                                by_rep.values()]}]}],
        "tables": [
            {"title": "By stage", "headers": ["Stage", "Opportunities", "Expected revenue"],
             "rows": [[k, v[0], money(v[1])] for k, v in by_stage.items()]},
            {"title": "By rep", "headers": ["Rep", "Opportunities", "Expected", "Weighted"],
             "rows": [[k, v[0], money(v[1]), money(v[2])] for k, v in by_rep.items()]},
            {"title": "By source", "headers": ["Source", "Opportunities", "Expected revenue"],
             "rows": [[k, v[0], money(v[1])] for k, v in by_source.items()]},
            {"title": "Opportunities", "headers": ["Number", "Title", "Customer", "Stage", "Rep",
                                                   "Expected", "Probability %", "Close"],
             "rows": [[x.number, x.name, x.display_company, str(x.stage or ""), _name(x.user),
                       money(x.expected_revenue), x.probability,
                       x.expected_close.isoformat() if x.expected_close else ""]
                      for x in rows]}]}


def winloss(f):
    closed = f.scoped(f.leads).filter(
        Q(won_at__date__gte=f.start, won_at__date__lte=f.end) |
        Q(lost_at__date__gte=f.start, lost_at__date__lte=f.end, merged_into__isnull=True))
    won = [x for x in closed if x.is_won]
    lost = [x for x in closed if x.status == "lost"]
    won_v = sum((x.expected_revenue for x in won), Decimal(0))
    lost_v = sum((x.expected_revenue for x in lost), Decimal(0))
    reasons = defaultdict(lambda: [0, Decimal(0)])
    for x in lost:
        r = reasons[x.lost_reason.label if x.lost_reason else "No reason"]
        r[0] += 1
        r[1] += x.expected_revenue
    reps = defaultdict(lambda: [0, 0, Decimal(0)])
    for x in won:
        reps[_name(x.user)][0] += 1
        reps[_name(x.user)][2] += x.expected_revenue
    for x in lost:
        reps[_name(x.user)][1] += 1
    days = [(x.won_at - x.created_at).days for x in won]
    return {
        "kpis": [("Won", len(won)), ("Lost", len(lost)),
                 ("Win rate", f"{pct(len(won), len(won) + len(lost))}%"),
                 ("Won revenue", money(won_v)), ("Lost revenue", money(lost_v)),
                 ("Won : lost", f"{len(won)}:{len(lost)}"),
                 ("Average days to win", round(sum(days) / len(days)) if days else "–")],
        "charts": [{"id": "reasons", "type": "doughnut", "title": "Lost deals by reason",
                    "labels": list(reasons), "money": False,
                    "datasets": [{"label": "Deals", "data": [v[0] for v in reasons.values()]}]},
                   {"id": "reps", "type": "bar", "title": "Won and lost by rep",
                    "labels": list(reps), "money": False,
                    "datasets": [{"label": "Won", "data": [v[0] for v in reps.values()]},
                                 {"label": "Lost", "data": [v[1] for v in reps.values()]}]}],
        "tables": [
            {"title": "Lost reasons", "headers": ["Reason", "Deals", "Revenue lost"],
             "rows": [[k, v[0], money(v[1])] for k, v in reasons.items()]},
            {"title": "By rep", "headers": ["Rep", "Won", "Lost", "Win rate", "Won revenue"],
             "rows": [[k, v[0], v[1], f"{pct(v[0], v[0] + v[1])}%", money(v[2])]
                      for k, v in reps.items()]},
            {"title": "Closed deals", "headers": ["Number", "Title", "Customer", "Result",
                                                  "Reason", "Revenue", "Rep"],
             "rows": [[x.number, x.name, x.display_company, x.status,
                       x.lost_reason.label if x.lost_reason else "", money(x.expected_revenue),
                       _name(x.user)] for x in won + lost]}]}


def forecast(f):
    rows = list(f.scoped(f.leads.filter(kind=Lead.OPPORTUNITY).open()).select_related("user"))
    months = OrderedDict()
    today = timezone.localdate()
    m = today.replace(day=1)
    for _ in range(6):
        months[f"{m:%Y-%m}"] = [Decimal(0), Decimal(0), 0]
        m = (m + timedelta(days=32)).replace(day=1)
    late, none = [Decimal(0), Decimal(0), 0], [Decimal(0), Decimal(0), 0]
    for x in rows:
        if x.expected_close is None:
            bucket = none
        elif x.expected_close < today.replace(day=1):
            bucket = late
        else:
            bucket = months.setdefault(f"{x.expected_close:%Y-%m}", [Decimal(0), Decimal(0), 0])
        bucket[0] += x.expected_revenue
        bucket[1] += x.weighted_revenue
        bucket[2] += 1
    labels = list(months)
    won_by_month = {}
    for x in f.scoped(f.leads).filter(won_at__isnull=False,
                                      won_at__date__gte=today.replace(day=1) - timedelta(days=180)):
        k = f"{timezone.localtime(x.won_at):%Y-%m}"
        won_by_month[k] = won_by_month.get(k, Decimal(0)) + x.expected_revenue
    return {
        "kpis": [("Weighted, next 3 months", money(sum(v[1] for v in list(months.values())[:3]))),
                 ("Unweighted, next 3 months", money(sum(v[0] for v in
                                                         list(months.values())[:3]))),
                 ("Past their close date", f"{late[2]} ({money(late[0])})"),
                 ("Without a close date", f"{none[2]} ({money(none[0])})")],
        "charts": [{"id": "forecast", "type": "bar", "title": "Expected revenue by close month",
                    "labels": labels, "money": True,
                    "datasets": [{"label": "Expected", "data": [float(months[k][0])
                                                                for k in labels]},
                                 {"label": "Weighted", "data": [float(months[k][1])
                                                                for k in labels]}]},
                   {"id": "won", "type": "line", "title": "Won revenue, last six months",
                    "labels": sorted(won_by_month), "money": True,
                    "datasets": [{"label": "Won", "data": [float(won_by_month[k]) for k in
                                                           sorted(won_by_month)]}]}],
        "tables": [{"title": "By close month", "headers": ["Month", "Opportunities", "Expected",
                                                           "Weighted"],
                    "rows": [["Overdue", late[2], money(late[0]), money(late[1])]]
                    + [[k, v[2], money(v[0]), money(v[1])] for k, v in months.items()]
                    + [["No close date", none[2], money(none[0]), money(none[1])]]}]}


def activities(f):
    today = timezone.localdate()
    qs = Activity.objects.filter(company=f.company)
    if f.user:
        qs = qs.filter(user_id=f.user)
    if f.team:
        qs = qs.filter(user__crm_memberships__team_id=f.team)
    period = qs.filter(due_date__gte=f.start, due_date__lte=f.end)
    rows = (period.values("user__first_name", "user__last_name", "user__email")
            .annotate(n_done=Count("pk", filter=Q(done=True)),
                      n_planned=Count("pk", filter=Q(done=False, due_date__gte=today)),
                      n_overdue=Count("pk", filter=Q(done=False, due_date__lt=today)),
                      n_visits=Count("pk", filter=Q(done=True,
                                                  activity_type__category=ActivityType.VISIT)),
                      n_calls=Count("pk", filter=Q(done=True,
                                                 activity_type__category=ActivityType.CALL)),
                      n_offers=Count("pk", filter=Q(activity_type__category=ActivityType.OFFER)))
            .order_by("user__first_name"))
    names = [f"{r['user__first_name']} {r['user__last_name']}".strip() or r["user__email"]
             for r in rows]
    by_type = (period.filter(done=True).values("activity_type__name").annotate(n=Count("pk"))
               .order_by("-n"))
    offers = period.filter(activity_type__category=ActivityType.OFFER, done=True)
    acc = offers.filter(offer_outcome=Activity.ACCEPTED).count()
    return {
        "kpis": [("Done", period.filter(done=True).count()),
                 ("Overdue now", qs.filter(done=False, due_date__lt=today).count()),
                 ("Field visits done", period.filter(
                     done=True, activity_type__category=ActivityType.VISIT).count()),
                 ("Near-expiry offers accepted", f"{acc} of {offers.count()}")],
        "charts": [{"id": "reps", "type": "bar", "title": "Activities per rep", "labels": names,
                    "money": False,
                    "datasets": [{"label": "Done", "data": [r["n_done"] for r in rows]},
                                 {"label": "Overdue", "data": [r["n_overdue"] for r in rows]},
                                 {"label": "Planned", "data": [r["n_planned"] for r in rows]}]},
                   {"id": "types", "type": "doughnut", "title": "Done by type",
                    "labels": [r["activity_type__name"] for r in by_type], "money": False,
                    "datasets": [{"label": "Done", "data": [r["n"] for r in by_type]}]}],
        "tables": [{"title": "Per rep", "headers": ["Rep", "Done", "Visits", "Calls", "Offers",
                                                    "Planned", "Overdue"],
                    "rows": [[n, r["n_done"], r["n_visits"], r["n_calls"], r["n_offers"], r["n_planned"],
                              r["n_overdue"]] for n, r in zip(names, rows)]}]}


def conversion(f):
    created = f.scoped(f.leads).filter(created_at__date__gte=f.start,
                                       created_at__date__lte=f.end, merged_into__isnull=True)

    def rates(group_field, label_fn):
        out = defaultdict(lambda: [0, 0, 0])
        for x in created.select_related("team", "campaign"):
            k = label_fn(x)
            out[k][0] += 1
            if x.converted_at or x.kind == Lead.OPPORTUNITY:
                out[k][1] += 1
            if x.is_won:
                out[k][2] += 1
        return out

    total = rates(None, lambda x: "All")["All"] if created.exists() else [0, 0, 0]
    teams = rates("team", lambda x: str(x.team or "No team"))
    sources = rates("source", lambda x: x.get_source_display())
    camps = rates("campaign", lambda x: str(x.campaign or "No campaign"))

    def table(title, d):
        return {"title": title, "headers": ["", "Created", "Qualified (opportunity)",
                                            "Qualified %", "Won", "Won %"],
                "rows": [[k, v[0], v[1], f"{pct(v[1], v[0])}%", v[2], f"{pct(v[2], v[0])}%"]
                         for k, v in d.items()]}

    return {
        "kpis": [("Created in the period", total[0]),
                 ("Lead → opportunity", f"{pct(total[1], total[0])}%"),
                 ("Opportunity → won", f"{pct(total[2], total[1])}%"),
                 ("Lead → won", f"{pct(total[2], total[0])}%")],
        "charts": [{"id": "funnel", "type": "bar", "title": "Funnel",
                    "labels": ["Created", "Qualified", "Won"], "money": False,
                    "datasets": [{"label": "Records", "data": total}]},
                   {"id": "sources", "type": "bar", "title": "Won % by source",
                    "labels": list(sources), "money": False,
                    "datasets": [{"label": "Won %", "data": [pct(v[2], v[0])
                                                            for v in sources.values()]}]}],
        "tables": [table("By team", teams), table("By source", sources),
                   table("By campaign", camps)]}


def lapsed(f):
    from .integrations import lapsed_customers
    rows = lapsed_customers(f.company)
    src = rows[0][1].get("source") if rows else "crm"
    value = sum((s.get("revenue_12m", 0) for _p, s, _d in rows), Decimal(0))
    return {
        "intro": "Purchase history from " + ("the ERP sales app." if src == "erp" else
                                             "won CRM opportunities (the ERP sales history "
                                             "replaces it after the merge)."),
        "kpis": [("Lapsed regular customers", len(rows)),
                 ("Their purchases, last 12 months", money(value))],
        "charts": [],
        "tables": [{"title": "Lapsed customers",
                    "headers": ["Customer", "Business type", "Region", "Rep", "Last order",
                                "Days since", "Orders (12 months)", "Revenue (12 months)"],
                    "rows": [[p.name, str(p.partner_type or ""), str(p.region or ""),
                              _name(p.salesperson), s["last_order_date"].isoformat(), d,
                              s.get("orders_12m", 0), money(s.get("revenue_12m", 0))]
                             for p, s, d in rows],
                    "links": [f"/crm/accounts/{p.pk}/" for p, _s, _d in rows]}]}


def targets(f):
    from .views.config import achievement, month_start
    rows = []
    qs = SalesTarget.objects.filter(company=f.company, month__gte=month_start(f.start),
                                    month__lte=f.end).select_related("team", "user")
    if f.team:
        qs = qs.filter(team_id=f.team)
    if f.user:
        qs = qs.filter(user_id=f.user)
    for t in qs.order_by("month", "team__name"):
        a = achievement(f.company, t.team, t.user, t.month)
        rows.append([f"{t.month:%Y-%m}", str(t.team), _name(t.user) if t.user else "Whole team",
                     money(t.revenue), money(a["revenue"]), f"{pct(a['revenue'], t.revenue)}%",
                     t.won_deals, a["won_deals"], t.visits, a["visits"]])
    return {"kpis": [("Targets in the period", len(rows))], "charts": [],
            "tables": [{"title": "Targets", "headers": [
                "Month", "Team", "Rep", "Revenue target", "Won revenue", "Achieved",
                "Deals target", "Won deals", "Visits target", "Visits done"], "rows": rows}]}


BUILDERS = {"pipeline": pipeline, "winloss": winloss, "forecast": forecast,
            "activities": activities, "conversion": conversion, "lapsed": lapsed,
            "targets": targets}


def build(key, f):
    title, intro = REPORTS[key]
    data = {"title": title, "intro": intro, "kpis": [], "charts": [], "tables": []}
    data.update(BUILDERS[key](f))
    return data
