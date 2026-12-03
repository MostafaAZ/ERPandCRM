"""CRM business rules: stages and probability, winning and losing,
scoring, assignment, duplicates and merging, conversion, activities and
plans, visit routes, segments and campaigns.

Views call these functions; tests exercise them directly. Every change that
matters is written to the audit trail.
"""
import math
import re
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from core.models import Sequence
from core.rules import rule_int
from core.services import audit, notify

from .models import (AccountProfile, Activity, ActivityPlanStep, ActivityType, AssignmentRule,
                     CampaignTarget, Lead, LeadProduct, ScoringRule, Stage, TeamMember)


class CrmError(Exception):
    """A business rule refused the action; the message is shown to the user."""


def _ref(lead):
    return f"CRM-{lead.pk}"


# ---------------------------------------------------------------------------
# Numbers, stages, probability, won / lost
# ---------------------------------------------------------------------------
def next_number(company):
    return Sequence.next(company, "crm", prefix="CRM/{year}/")


def first_stage(team, company):
    return Stage.for_team(team, company).filter(is_won=False).first()


def stages_for(team, company):
    return Stage.for_team(team, company)


def set_stage(lead, stage, user, request=None):
    """Move an opportunity to ``stage``. Probability follows the stage unless
    it was set by hand; a won stage wins the deal, leaving it reopens it."""
    if lead.status in ("lost", "merged"):
        raise CrmError("Restore the opportunity before moving it.")
    if stage.company_id != lead.company_id:
        raise CrmError("Unknown stage.")
    allowed = set(Stage.for_team(lead.team, lead.company).values_list("pk", flat=True))
    if stage.pk not in allowed:
        raise CrmError(f"{stage} is not a stage of the {lead.team or 'shared'} pipeline.")
    old = lead.stage
    if old == stage:
        return lead
    now = timezone.now()
    lead.stage = stage
    lead.stage_changed_at = now
    if lead.kind == Lead.LEAD:
        lead.kind, lead.converted_at = Lead.OPPORTUNITY, lead.converted_at or now
    if stage.is_won:
        lead.won_at, lead.probability = now, 100
        _mark_customer(lead)
    else:
        lead.won_at = None
        if not lead.probability_manual or lead.probability == 100:
            lead.probability = stage.probability
            lead.probability_manual = False
    lead.save()
    audit(user, "stage", f"{lead}: {old or '–'} → {stage}", _ref(lead),
          old=str(old or ""), new=str(stage), request=request, company=lead.company)
    return lead


def set_probability(lead, value, user, request=None):
    value = int(value)
    if not 0 <= value <= 100:
        raise CrmError("The probability is between 0 and 100%.")
    if value == 100 and not lead.is_won:
        raise CrmError("Only a won deal is 100% likely. Move it to the won stage instead.")
    old = lead.probability
    lead.probability, lead.probability_manual = value, True
    lead.save(update_fields=["probability", "probability_manual", "updated_at"])
    audit(user, "update", f"{lead}: probability set to {value}%", _ref(lead), old=old,
          new=value, request=request, company=lead.company)


def restore_auto_probability(lead, user, request=None):
    lead.probability_manual = False
    if lead.is_won:
        lead.probability = 100
    elif lead.stage_id:
        lead.probability = lead.stage.probability
    lead.save(update_fields=["probability", "probability_manual", "updated_at"])
    audit(user, "update", f"{lead}: automatic probability {lead.probability}%", _ref(lead),
          request=request, company=lead.company)


def _mark_customer(lead):
    if lead.partner_id:
        top = lead.partner.commercial_partner
        if not top.is_customer:
            top.is_customer = True
            top.save(update_fields=["is_customer"])
        profile = ensure_profile(top)
        if profile.status in (AccountProfile.PROSPECT, AccountProfile.LAPSED,
                              AccountProfile.LOST):
            profile.status = AccountProfile.ACTIVE
            profile.save(update_fields=["status", "updated_at"])


def mark_won(lead, user, request=None):
    if lead.status != "open":
        raise CrmError("Only an open opportunity can be won.")
    won = Stage.for_team(lead.team, lead.company).filter(is_won=True).first()
    if won is None:
        raise CrmError("This pipeline has no won stage. Ask your sales manager to add one.")
    return set_stage(lead, won, user, request)


def mark_lost(lead, reason, user, note="", request=None):
    if lead.status != "open":
        raise CrmError("Only an open lead or opportunity can be marked lost.")
    if reason is None:
        raise CrmError("Choose a lost reason.")
    lead.active, lead.lost_reason, lead.lost_note = False, reason, note[:255]
    lead.lost_at, lead.probability = timezone.now(), 0
    lead.save()
    audit(user, "lost", f"{lead} lost: {reason.label}", _ref(lead), new=note,
          request=request, company=lead.company)


def restore(lead, user, request=None):
    if lead.status != "lost":
        raise CrmError("Only a lost record can be restored.")
    lead.active, lead.lost_reason, lead.lost_note, lead.lost_at = True, None, "", None
    lead.probability = lead.stage.probability if lead.stage_id else 10
    lead.probability_manual = False
    lead.save()
    audit(user, "restore", f"{lead} restored", _ref(lead), request=request,
          company=lead.company)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def _matches(rule, lead):
    v = (rule.value or "").strip().lower()
    c = rule.criterion
    if c == "account_type":
        t = lead.account_type
        return bool(t) and v in (t.code.lower(), t.name.lower())
    if c == "region":
        return bool(lead.region_id) and lead.region.name.lower() == v
    if c == "species":
        return any(v == s.name.lower() for s in lead.species.all()) if lead.pk else False
    if c == "herd_min":
        return (lead.herd_size or 0) >= Decimal(v or 0)
    if c == "product_line":
        p = lead.product_line
        return bool(p) and v in (p.code.lower(), p.name.lower())
    if c == "source":
        return lead.source == v or lead.get_source_display().lower() == v
    if c == "has_email":
        return bool(lead.email or (lead.partner_id and lead.partner.email))
    if c == "has_phone":
        return bool(lead.phone or (lead.partner_id and (lead.partner.phone or
                                                         lead.partner.mobile)))
    if c == "has_products":
        return lead.pk is not None and lead.products.exists()
    if c == "revenue_min":
        return lead.expected_revenue >= Decimal(v or 0)
    if c == "existing_customer":
        return bool(lead.partner_id and lead.partner.commercial_partner.is_customer)
    if c == "campaign":
        return lead.campaign_id is not None
    return False


def compute_score(lead):
    """Score 0–100 and the rules that produced it: [(label, points)]."""
    total, detail = 0, []
    for r in ScoringRule.objects.filter(company=lead.company, is_active=True):
        if _matches(r, lead):
            total += r.points
            detail.append([str(r), r.points])
    return max(0, min(100, total)), detail


def apply_score(lead, save=True):
    lead.score, lead.score_detail = compute_score(lead)
    if save and lead.pk:
        Lead.objects.filter(pk=lead.pk).update(score=lead.score, score_detail=lead.score_detail)
    return lead.score


def grade(score, company):
    if score >= rule_int("crm_score_hot", company):
        return "hot"
    if score >= rule_int("crm_score_warm", company):
        return "warm"
    return "cold"


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------
def _rule_matches(rule, lead):
    regions = set(rule.regions.values_list("pk", flat=True))
    if regions and lead.region_id not in regions:
        return False
    if rule.product_line_id and rule.product_line_id != lead.product_line_id:
        return False
    types = set(rule.account_types.values_list("pk", flat=True))
    if types and lead.account_type_id not in types:
        return False
    return lead.score >= rule.min_score


def open_load(user, company):
    return Lead.objects.filter(company=company, user=user).open().count()


def pick_member(team, region, company):
    """The team member covering ``region`` with the fewest open leads (ties:
    the one assigned longest ago). None if nobody is available."""
    best = None
    for m in team.active_members().filter(auto_assign=True):
        if not m.covers(region):
            continue
        load = open_load(m.user, company)
        if m.max_open and load >= m.max_open:
            continue
        last = (Lead.objects.filter(company=company, user=m.user, assigned_at__isnull=False)
                .order_by("-assigned_at").values_list("assigned_at", flat=True).first())
        key = (load, last or timezone.make_aware(timezone.datetime(1970, 1, 1)), m.user_id)
        if best is None or key < best[0]:
            best = (key, m.user)
    return best[1] if best else None


def assign(lead, user=None, request=None, force=False):
    """Give an unassigned lead a team and a rep using the first matching
    assignment rule. Returns the rule used, or None."""
    if lead.user_id and lead.team_id and not force:
        return None
    for r in AssignmentRule.objects.filter(company=lead.company, is_active=True):
        if not _rule_matches(r, lead):
            continue
        rep = r.user if r.user_id and r.user.is_active else pick_member(r.team, lead.region,
                                                                          lead.company)
        lead.team = r.team
        if rep is not None:
            lead.user = rep
            lead.assigned_at = timezone.now()
        if lead.kind == Lead.OPPORTUNITY and (
                lead.stage_id is None or lead.stage not in Stage.for_team(r.team, lead.company)):
            lead.stage = first_stage(r.team, lead.company)
        lead.save()
        audit(user, "assign", f"{lead} assigned to {rep or 'nobody'} in {r.team} by rule "
                              f"{r.name}", _ref(lead), request=request, company=lead.company)
        if rep is not None and (user is None or rep.pk != user.pk):
            notify(rep, f"New {lead.get_kind_display().lower()} for you: {lead.name}",
                   lead.get_absolute_url(), email=False)
        return r
    return None


def assign_unassigned(company, user=None):
    n = 0
    for lead in Lead.objects.filter(company=company, user__isnull=True).open():
        if assign(lead, user):
            n += 1
    return n


# ---------------------------------------------------------------------------
# Creating leads
# ---------------------------------------------------------------------------
def create_lead(company, actor, request=None, auto_assign=True, **fields):
    """Create a lead or opportunity. ``actor`` is who records it; ``fields`` may hold
    ``user`` (the owner)."""
    species = fields.pop("species", None)
    lead = Lead(company=company, created_by=actor, **fields)
    if not lead.number:
        lead.number = next_number(company)
    if lead.user_id and not lead.assigned_at:
        lead.assigned_at = timezone.now()
    if lead.kind == Lead.OPPORTUNITY and lead.stage_id is None:
        lead.stage = first_stage(lead.team, company)
        lead.converted_at = timezone.now()
    if lead.stage_id and not lead.probability_manual:
        lead.probability = lead.stage.probability
    lead.save()
    if species:
        lead.species.set(species)
    apply_score(lead)
    audit(actor, "create", f"Created {lead.get_kind_display().lower()} {lead}", _ref(lead),
          request=request, company=company)
    if auto_assign and not lead.user_id:
        assign(lead, actor, request)
    return lead


# ---------------------------------------------------------------------------
# Duplicates and merging
# ---------------------------------------------------------------------------
def phone_key(phone):
    digits = re.sub(r"\D", "", phone or "")
    return digits[-9:] if len(digits) >= 7 else ""


def find_duplicates(lead):
    """Open leads and opportunities that look like the same enquiry: the same
    customer, email, phone (last 9 digits) or company name."""
    cond = Q()
    if lead.partner_id:
        top = lead.partner.commercial_partner
        cond |= Q(partner=top) | Q(partner__parent=top)
    if lead.email:
        cond |= Q(email__iexact=lead.email)
    if lead.company_name:
        cond |= Q(company_name__iexact=lead.company_name.strip())
    qs = Lead.objects.none()
    if cond:
        qs = Lead.objects.filter(company=lead.company, active=True, won_at__isnull=True) \
            .filter(cond)
    ids = set(qs.exclude(pk=lead.pk).values_list("pk", flat=True))
    key = phone_key(lead.phone)
    if key:
        for pk, phone in Lead.objects.filter(company=lead.company, active=True,
                                             won_at__isnull=True).exclude(pk=lead.pk) \
                .exclude(phone="").values_list("pk", "phone"):
            if phone_key(phone) == key:
                ids.add(pk)
    return Lead.objects.filter(pk__in=ids).order_by("created_at")


MERGE_FILL = ["partner", "company_name", "contact_name", "job_title", "email", "phone", "city",
              "region", "account_type", "herd_size", "product_line", "team", "user",
              "expected_close", "campaign"]


@transaction.atomic
def merge(leads, user, master=None, request=None):
    """Merge leads into one. The master is the given one, else the first
    opportunity, else the oldest record. Empty fields are filled from the
    others; products, activities and campaign targets move to the master;
    descriptions are kept; the others are closed and point to the master."""
    leads = list(leads)
    if len(leads) < 2:
        raise CrmError("Select at least two records to merge.")
    if len({lead.company_id for lead in leads}) > 1:
        raise CrmError("Records of different companies cannot be merged.")
    if any(lead.status != "open" for lead in leads):
        raise CrmError("Only open leads and opportunities can be merged.")
    if master is None:
        opps = [lead for lead in leads if lead.kind == Lead.OPPORTUNITY]
        master = min(opps or leads, key=lambda x: (x.created_at, x.pk))
    others = [lead for lead in leads if lead.pk != master.pk]
    notes = [master.description] if master.description else []
    for o in others:
        for f in MERGE_FILL:
            if not getattr(master, f) and getattr(o, f):
                setattr(master, f, getattr(o, f))
        master.expected_revenue = max(master.expected_revenue, o.expected_revenue)
        master.priority = max(master.priority, o.priority)
        if o.kind == Lead.OPPORTUNITY and master.kind == Lead.LEAD:
            master.kind = Lead.OPPORTUNITY
            master.stage = o.stage
            master.converted_at = o.converted_at
        text = f"Merged from {o.number} {o.name}"
        if o.description:
            text += f":\n{o.description}"
        notes.append(text)
        master.species.add(*o.species.all())
        existing = set(master.products.values_list("product_id", flat=True))
        for lp in o.products.all():
            if lp.product_id in existing:
                lp.delete()
            else:
                lp.lead = master
                lp.save(update_fields=["lead"])
        Activity.objects.filter(lead=o).update(lead=master)
        CampaignTarget.objects.filter(lead=o).update(lead=master)
        o.active, o.merged_into = False, master
        o.save(update_fields=["active", "merged_into", "updated_at"])
    master.description = "\n\n".join(notes)
    if master.kind == Lead.OPPORTUNITY and master.stage_id is None:
        master.stage = first_stage(master.team, master.company)
    if master.stage_id and not master.probability_manual:
        master.probability = master.stage.probability
    master.save()
    apply_score(master)
    audit(user, "merge", f"Merged {', '.join(o.number for o in others)} into {master.number}",
          _ref(master), request=request, company=master.company)
    return master


# ---------------------------------------------------------------------------
# Accounts and conversion
# ---------------------------------------------------------------------------
def ensure_profile(partner):
    top = partner.commercial_partner
    profile, _ = AccountProfile.objects.get_or_create(
        partner=top, defaults={"company_id": top.company_id,
                               "status": AccountProfile.ACTIVE if top.is_customer
                               else AccountProfile.PROSPECT})
    return profile


def matching_partners(lead):
    """Existing companies that may be this lead's customer."""
    from contacts.models import Partner

    cond = Q()
    if lead.company_name:
        cond |= Q(name__iexact=lead.company_name.strip())
    if lead.email:
        cond |= Q(email__iexact=lead.email)
        domain = lead.email.split("@")[-1].lower()
        if domain and domain not in ("gmail.com", "yahoo.com", "hotmail.com", "outlook.com"):
            cond |= Q(email__iendswith="@" + domain)
    key = phone_key(lead.phone)
    if not cond and not key:
        return Partner.objects.none()
    qs = Partner.objects.for_company(lead.company).filter(cond) if cond else []
    tops = {p.commercial_partner.pk for p in qs}
    if key:
        for p in Partner.objects.for_company(lead.company).exclude(phone="", mobile=""):
            if key in (phone_key(p.phone), phone_key(p.mobile)):
                tops.add(p.commercial_partner.pk)
    return Partner.objects.filter(pk__in=tops, is_company=True)


def _create_partner(lead, user):
    from contacts.models import Partner

    name = lead.company_name or lead.contact_name or lead.name
    p = Partner.objects.create(
        company=lead.company, name=name, is_company=True, is_customer=True,
        partner_type=lead.account_type, email=lead.email if not lead.contact_name else "",
        phone=lead.phone if not lead.contact_name else "", city=lead.city, region=lead.region,
        country=lead.company.country, herd_size=lead.herd_size, salesperson=lead.user)
    p.species.set(lead.species.all())
    if lead.contact_name and lead.company_name:
        Partner.objects.create(company=lead.company, parent=p, is_company=False,
                               name=lead.contact_name, job_title=lead.job_title,
                               email=lead.email, phone=lead.phone, is_customer=True)
    # May be sold to, but has not bought yet: a prospect until a deal is won.
    AccountProfile.objects.create(company=lead.company, partner=p,
                                  status=AccountProfile.PROSPECT)
    return p


@transaction.atomic
def convert(lead, user, action="create", partner=None, team=None, salesperson=None,
            merge_with=(), request=None):
    """Turn a lead into an opportunity. ``action``: ``create`` a new customer
    from the lead's details, ``link`` to ``partner``, or ``none``."""
    if lead.kind != Lead.LEAD or lead.status != "open":
        raise CrmError("Only an open lead can be converted.")
    if action == "link" and partner is None:
        raise CrmError("Choose the customer to link.")
    if partner is not None and partner.company_id != lead.company_id:
        raise CrmError("Unknown customer.")
    if merge_with:
        lead = merge([lead, *merge_with], user, master=lead, request=request)
    if team is not None:
        lead.team = team
    if salesperson is not None:
        if lead.user_id != salesperson.pk:
            lead.assigned_at = timezone.now()
        lead.user = salesperson
    if action == "create":
        partner = _create_partner(lead, user)
        audit(user, "create", f"Created customer {partner} from {lead.number}",
              f"PARTNER-{partner.pk}", request=request, company=lead.company)
    if partner is not None:
        lead.partner = partner
        top = partner.commercial_partner
        if not top.salesperson_id and lead.user_id:
            top.salesperson = lead.user
            top.save(update_fields=["salesperson"])
        ensure_profile(top)
    lead.kind = Lead.OPPORTUNITY
    lead.converted_at = timezone.now()
    if lead.stage_id is None or lead.stage not in Stage.for_team(lead.team, lead.company):
        lead.stage = first_stage(lead.team, lead.company)
    if lead.stage_id and not lead.probability_manual:
        lead.probability = lead.stage.probability
    lead.save()
    apply_score(lead)
    audit(user, "convert", f"Converted {lead.number} to an opportunity"
                           f"{' for ' + str(lead.partner) if lead.partner_id else ''}",
          _ref(lead), request=request, company=lead.company)
    return lead


# ---------------------------------------------------------------------------
# Activities, plans, routes
# ---------------------------------------------------------------------------
def schedule(company, user, activity_type, summary="", due_date=None, assignee=None, lead=None,
             partner=None, campaign=None, note="", request=None, **extra):
    due_date = due_date or timezone.localdate() + timedelta(days=activity_type.default_days)
    if partner is None and lead is not None and lead.partner_id:
        partner = lead.partner.commercial_partner
    act = Activity.objects.create(
        company=company, activity_type=activity_type,
        summary=summary or activity_type.default_summary or activity_type.name,
        due_date=due_date, user=assignee or user, lead=lead, partner=partner,
        campaign=campaign, note=note, created_by=user, **extra)
    audit(user, "create", f"Planned {act} on {due_date:%d %b %Y} for {act.user}",
          f"ACT-{act.pk}", request=request, company=company)
    return act


def mark_done(activity, user, outcome="", offer_outcome="", request=None):
    if activity.done:
        raise CrmError("This activity is already done.")
    activity.done, activity.done_at = True, timezone.now()
    if outcome:
        activity.outcome = outcome
    if activity.is_offer:
        activity.offer_outcome = offer_outcome or activity.offer_outcome or Activity.PENDING
    activity.save()
    audit(user, "done", f"Done: {activity}", f"ACT-{activity.pk}", new=outcome[:200],
          request=request, company=activity.company)
    return activity.activity_type.next_type


def launch_plan(plan, user, lead=None, partner=None, start=None, request=None):
    if (lead is None) == (partner is None):
        raise CrmError("Launch a plan on one lead or one account.")
    start = start or timezone.localdate()
    created = []
    owner = (lead.user if lead else partner.salesperson) or user
    team = lead.team if lead else None
    for step in plan.steps.select_related("activity_type", "user"):
        if step.assign_to == ActivityPlanStep.SPECIFIC and step.user_id:
            who = step.user
        elif step.assign_to == ActivityPlanStep.LEADER and team and team.leader_id:
            who = team.leader
        else:
            who = owner
        created.append(schedule(plan.company, user, step.activity_type, step.summary,
                                start + timedelta(days=step.days_after), who, lead=lead,
                                partner=partner, request=request))
    audit(user, "plan", f"Launched plan {plan} on {lead or partner} ({len(created)} activities)",
          _ref(lead) if lead else f"PARTNER-{partner.pk}", request=request,
          company=plan.company)
    return created


def _dist(a, b):
    """Straight-line distance in km between two (lat, lon) pairs."""
    lat1, lon1, lat2, lon2 = map(math.radians, map(float, (*a, *b)))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def order_route(route):
    """Order the stops by nearest neighbour from the first stop. Stops whose
    account has no coordinates keep their place at the end."""
    stops = list(route.stops.select_related("partner").order_by("route_order", "pk"))
    placed = [s for s in stops if s.partner and s.partner.latitude is not None
              and s.partner.longitude is not None]
    rest = [s for s in stops if s not in placed]
    ordered = []
    if placed:
        current = placed.pop(0)
        ordered.append(current)
        while placed:
            here = (current.partner.latitude, current.partner.longitude)
            current = min(placed, key=lambda s: _dist(here, (s.partner.latitude,
                                                             s.partner.longitude)))
            placed.remove(current)
            ordered.append(current)
    for i, s in enumerate(ordered + rest, start=1):
        if s.route_order != i:
            s.route_order = i
            s.save(update_fields=["route_order"])
    return ordered + rest


def route_distance(stops):
    pts = [(s.partner.latitude, s.partner.longitude) for s in stops
           if s.partner and s.partner.latitude is not None and s.partner.longitude is not None]
    return round(sum(_dist(a, b) for a, b in zip(pts, pts[1:])), 1)


def visit_due_accounts(company, user=None, region=None):
    """Accounts whose last done visit is older than their visit interval."""
    from contacts.models import Partner

    default = rule_int("crm_visit_interval_days", company)
    today = timezone.localdate()
    qs = Partner.objects.for_company(company).filter(is_company=True, is_active=True,
                                                     is_customer=True)
    if user is not None:
        qs = qs.filter(Q(salesperson=user) | Q(crm_profile__reps__user=user)).distinct()
    if region is not None:
        qs = qs.filter(region=region)
    out = []
    for p in qs.select_related("region", "crm_profile"):
        profile = getattr(p, "crm_profile", None)
        interval = (profile.visit_interval_days if profile and profile.visit_interval_days
                    else default)
        last = (Activity.objects.filter(partner=p, done=True,
                                        activity_type__category=ActivityType.VISIT)
                .order_by("-due_date").values_list("due_date", flat=True).first())
        if last is None or (today - last).days >= interval:
            out.append((p, last, interval))
    return out


# ---------------------------------------------------------------------------
# Segments and campaigns
# ---------------------------------------------------------------------------
def segment_accounts(segment):
    from contacts.models import Partner

    qs = Partner.objects.for_company(segment.company).filter(
        is_company=True, is_active=True, parent__isnull=True).filter(
        Q(is_customer=True) | Q(crm_profile__isnull=False))
    if segment.account_types.exists():
        qs = qs.filter(partner_type__in=segment.account_types.all())
    if segment.species.exists():
        qs = qs.filter(species__in=segment.species.all())
    if segment.regions.exists():
        qs = qs.filter(region__in=segment.regions.all())
    if segment.min_herd_size:
        qs = qs.filter(herd_size__gte=segment.min_herd_size)
    statuses = [s.strip() for s in segment.statuses.split(",") if s.strip()]
    if statuses:
        cond = Q(crm_profile__status__in=statuses)
        if AccountProfile.PROSPECT in statuses:
            cond |= Q(crm_profile__isnull=True, is_customer=False)
        if AccountProfile.ACTIVE in statuses:
            cond |= Q(crm_profile__isnull=True, is_customer=True)
        qs = qs.filter(cond)
    tiers = [t.strip().upper() for t in segment.tiers.split(",") if t.strip()]
    if tiers:
        qs = qs.filter(crm_profile__tier__in=tiers)
    if segment.rep_id:
        qs = qs.filter(Q(salesperson=segment.rep) | Q(crm_profile__reps__user=segment.rep))
    if segment.customers_only:
        qs = qs.filter(is_customer=True)
    if segment.cold_chain_only:
        qs = qs.filter(cold_chain_capable=True)
    return qs.distinct().order_by("name")


def rep_for(partner, product_line=None):
    profile = getattr(partner, "crm_profile", None)
    if profile and product_line is not None:
        r = profile.reps.filter(product_line=product_line).select_related("user").first()
        if r:
            return r.user
    return partner.salesperson


def build_targets(campaign, user, request=None):
    """Add the accounts of the campaign's segments (and its regions and
    species, when set) to its target list. Returns how many were added."""
    from contacts.models import Partner

    ids = set()
    for seg in campaign.segments.all():
        ids |= set(segment_accounts(seg).values_list("pk", flat=True))
    qs = Partner.objects.filter(pk__in=ids)
    if campaign.regions.exists():
        qs = qs.filter(region__in=campaign.regions.all())
    if campaign.species.exists():
        qs = qs.filter(species__in=campaign.species.all())
    existing = set(campaign.targets.values_list("partner_id", flat=True))
    added = 0
    for p in qs.distinct().select_related("crm_profile"):
        if p.pk in existing:
            continue
        CampaignTarget.objects.create(campaign=campaign, partner=p,
                                      user=rep_for(p, campaign.product_line))
        added += 1
    audit(user, "update", f"Campaign {campaign}: {added} accounts added to the target list",
          f"CAMPAIGN-{campaign.pk}", request=request, company=campaign.company)
    return added


def campaign_activities(campaign, targets, activity_type, user, due_date=None, summary="",
                        request=None):
    n = 0
    for t in targets:
        schedule(campaign.company, user, activity_type, summary or f"{campaign.name}: "
                 f"{activity_type.name.lower()}", due_date, t.user or user, partner=t.partner,
                 campaign=campaign, request=request)
        if t.status == CampaignTarget.TO_CONTACT:
            t.status = CampaignTarget.CONTACTED
            t.save(update_fields=["status"])
        n += 1
    return n


def campaign_opportunities(campaign, targets, user, request=None):
    n = 0
    for t in targets:
        if t.lead_id:
            continue
        team = None
        if campaign.product_line_id:
            team = campaign.product_line.teams.filter(is_active=True).first()
        lead = create_lead(campaign.company, user, request, auto_assign=False,
                           kind=Lead.OPPORTUNITY, name=f"{campaign.name} – {t.partner.name}",
                           partner=t.partner, region=t.partner.region,
                           account_type=t.partner.partner_type, herd_size=t.partner.herd_size,
                           product_line=campaign.product_line, team=team,
                           user=t.user or t.partner.salesperson, source="campaign",
                           campaign=campaign, expected_close=campaign.end_date,
                           species=list(t.partner.species.all()))
        for product in campaign.products.all():
            LeadProduct.objects.create(lead=lead, product=product)
        apply_score(lead)
        t.lead, t.status = lead, CampaignTarget.CONVERTED
        t.save(update_fields=["lead", "status"])
        n += 1
    return n


def campaign_results(campaign):
    leads = Lead.objects.filter(campaign=campaign)
    won = leads.filter(won_at__isnull=False)
    won_value = sum((x.expected_revenue for x in won), Decimal(0))
    targets = campaign.targets.values("status").annotate(n=Count("pk"))
    by_status = {r["status"]: r["n"] for r in targets}
    total = sum(by_status.values())
    reached = total - by_status.get(CampaignTarget.TO_CONTACT, 0)
    acts = campaign.activities.all()
    return {
        "targets": total, "reached": reached,
        "reach_pct": round(100 * reached / total) if total else 0,
        "by_status": by_status,
        "activities": acts.count(), "activities_done": acts.filter(done=True).count(),
        "opportunities": leads.count(), "open": leads.open().count(), "won": won.count(),
        "lost": leads.filter(active=False, merged_into__isnull=True).count(),
        "won_value": won_value,
        "pipeline_value": sum((x.expected_revenue for x in leads.open()), Decimal(0)),
        "target_pct": round(100 * won_value / campaign.target_revenue)
        if campaign.target_revenue else None,
        "cost_per_win": (campaign.budget / won.count()).quantize(Decimal("0.01"))
        if won.exists() and campaign.budget else None,
    }


def product_lines_for(user, company):
    from .models import ProductLine

    return ProductLine.objects.filter(company=company, teams__members__user=user,
                                      teams__members__is_active=True).distinct()


def member_teams(user, company):
    from .models import SalesTeam

    return SalesTeam.objects.filter(company=company, members__user=user,
                                    members__is_active=True).distinct()


def is_team_member(user, team):
    return TeamMember.objects.filter(team=team, user=user, is_active=True).exists()
