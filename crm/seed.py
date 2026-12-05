"""Fictional CRM demo data for ``manage.py seed_demo``.

Every company, person, farm and figure here is invented."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

DEMO_DOMAIN = "demo.example"
PASSWORD = "Demo2026pass"

# Rough town positions so route ordering can be shown (fictional sites).
COORDS = {
    "Golden Wing Poultry Farms": (30.587, 31.502), "Al Amal Layer Farm": (31.040, 31.378),
    "El Nour Veterinary Pharmacy": (30.459, 31.179), "Sunrise Feed Mill": (30.786, 31.000),
    "Green Valley Dairy": (31.034, 30.468), "Delta Fattening Co.": (31.107, 30.939),
}


def seed(company, stdout):
    from contacts.models import Partner, PartnerType
    from core.models import ReasonCode, Region, Role, Species, User
    from products.models import Product, ProductCategory

    from . import services
    from .models import (AccountProfile, AccountRep, Activity, ActivityPlan, ActivityPlanStep,
                         ActivitySample, ActivityType, AssignmentRule, Campaign, CampaignTarget,
                         KeyPerson, Lead, LeadProduct, ProductLine, SalesTarget, SalesTeam,
                         ScoringRule, Segment, Stage, TeamMember, VisitRoute)

    if ProductLine.objects.filter(company=company).exists():
        return
    now = timezone.now()
    today = timezone.localdate()
    R = {r.name: r for r in Region.objects.filter(country=company.country)}
    S = {s.name: s for s in Species.objects.all()}
    T = {t.code: t for t in PartnerType.objects.all()}
    P = {p.sku: p for p in Product.objects.for_company(company)}
    C = {c.name: c for c in ProductCategory.objects.all()}
    reasons = {r.code: r for r in ReasonCode.objects.filter(kind="lost-reason")}

    # Users: the foundation seed has salesmgr, sales (poultry), sales2 (ruminants).
    users = {u.email.split("@")[0]: u for u in User.objects.filter(
        email__endswith="@" + DEMO_DOMAIN)}
    for local, first, last, role, title in [
            ("feedrep", "Sara", "Ezzat", "sales", "Sales Representative – Feed Additives"),
            ("marketing", "Dina", "Lotfy", "marketing", "Marketing Officer")]:
        u = users.get(local) or User.objects.create_user(
            f"{local}@{DEMO_DOMAIN}", PASSWORD, first_name=first, last_name=last,
            job_title=title, default_company=company)
        u.companies.add(company)
        u.roles.add(*Role.objects.filter(code=role))
        users[local] = u
    mgr, mona, ahmed, sara = users["salesmgr"], users["sales"], users["sales2"], users["feedrep"]

    # Product lines and teams --------------------------------------------------
    vm = ProductLine.objects.create(company=company, name="Vaccines and medicaments", code="vm",
                                    description="Vaccines, pharmaceuticals and disinfectants")
    vm.categories.set([c for n, c in C.items() if n in ("Vaccines", "Pharmaceuticals",
                                                        "Disinfectants")])
    fa = ProductLine.objects.create(company=company, name="Feed additives", code="fa",
                                    description="Premixes, vitamins, toxin binders")
    fa.categories.set([C["Feed additives"]])
    delta = [R[n] for n in ("Sharqia", "Dakahlia", "Qalyubia", "Gharbia", "Beheira",
                            "Alexandria", "Kafr El Sheikh", "Giza", "Cairo", "Monufia")]
    vm_team = SalesTeam.objects.create(company=company, name="Vaccines & Medicaments – Delta",
                                       product_line=vm, leader=mgr)
    vm_team.regions.set(delta)
    fa_team = SalesTeam.objects.create(company=company, name="Feed Additives", product_line=fa,
                                       leader=mgr, uses_leads=True)
    m1 = TeamMember.objects.create(team=vm_team, user=mona, max_open=25)
    m1.regions.set([R[n] for n in ("Sharqia", "Dakahlia", "Qalyubia", "Gharbia")])
    m2 = TeamMember.objects.create(team=vm_team, user=ahmed, max_open=25)
    m2.regions.set([R[n] for n in ("Beheira", "Alexandria", "Kafr El Sheikh", "Giza", "Cairo")])
    TeamMember.objects.create(team=fa_team, user=sara)
    TeamMember.objects.create(team=vm_team, user=mgr, auto_assign=False)

    # Stages: shared, and the feed team's own -------------------------------
    st = {}
    for seq, name, prob, won, req in [
            (10, "New", 10, False, ""), (20, "Qualified", 25, False, "Need, budget and decision "
                                                                       "maker known"),
            (30, "Farm visit / trial", 40, False, "Visited; trial or vaccination plan agreed"),
            (40, "Proposal sent", 60, False, "Prices and quantities sent"),
            (50, "Negotiation", 80, False, ""), (60, "Won", 100, True, "")]:
        st[name] = Stage.objects.create(company=company, name=name, sequence=seq,
                                        probability=prob, is_won=won, requirements=req)
    fst = {}
    for seq, name, prob, won in [(10, "New", 10, False), (20, "Samples given", 30, False),
                                 (30, "Trial running", 45, False),
                                 (40, "Trial results shown", 65, False),
                                 (50, "Proposal", 80, False), (60, "Won", 100, True)]:
        fst[name] = Stage.objects.create(company=company, team=fa_team, name=name, sequence=seq,
                                         probability=prob, is_won=won)

    # Activity types and plans ---------------------------------------------------
    at = {}
    for name, cat, days, summary in [
            ("Call", "call", 0, "Follow-up call"), ("Meeting", "meeting", 2, "Meeting"),
            ("Field visit", "visit", 1, "Farm visit"), ("To-do", "task", 3, ""),
            ("Near-expiry offer", "offer", 0, "Offer of a near-expiry lot"),
            ("Email (logged)", "email", 0, "Email")]:
        at[cat] = ActivityType.objects.create(company=company, name=name, category=cat,
                                              default_days=days, default_summary=summary)
    at["visit"].next_type = at["call"]
    at["visit"].save()
    at["offer"].next_type = at["call"]
    at["offer"].save()
    plan = ActivityPlan.objects.create(company=company, name="New poultry farm onboarding",
                                       description="Visit, call back, joint visit with the "
                                                   "manager, vaccination programme")
    for t, summ, d, who in [("visit", "First farm visit: flock, programme, current supplier", 0,
                             "owner"),
                            ("call", "Call back with the vaccination programme", 2, "owner"),
                            ("visit", "Joint visit with the sales manager", 7, "leader"),
                            ("task", "Send the proposal", 9, "owner")]:
        ActivityPlanStep.objects.create(plan=plan, activity_type=at[t], summary=summ,
                                        days_after=d, assign_to=who)
    plan2 = ActivityPlan.objects.create(company=company, name="Feed additive trial",
                                        description="Samples, trial follow-up, results")
    for t, summ, d in [("visit", "Deliver samples and agree the trial protocol", 0),
                       ("call", "Check the trial is running", 7),
                       ("visit", "Collect trial results (FCR, mortality)", 28),
                       ("meeting", "Present the trial results", 35)]:
        ActivityPlanStep.objects.create(plan=plan2, activity_type=at[t], summary=summ,
                                        days_after=d)
    ActivityPlan.objects.create(company=company, name="Key account quarterly review",
                                applies_to=ActivityPlan.ACCOUNT)

    # Scoring and assignment rules ---------------------------------------------
    for crit, value, pts, name in [
            ("account_type", "integrator", 25, "Integrated producer"),
            ("account_type", "poultry-farm", 15, "Poultry farm"),
            ("account_type", "feed-mill", 20, "Feed mill"),
            ("account_type", "dairy-farm", 15, "Dairy farm"),
            ("herd_min", "50000", 20, "Large flock (50,000+ birds)"),
            ("herd_min", "500", 10, "Herd of 500+ head"),
            ("has_phone", "", 10, "Phone number known"), ("has_email", "", 5, "Email known"),
            ("has_products", "", 15, "Products of interest named"),
            ("existing_customer", "", 15, "Already a customer"),
            ("source", "referral", 10, "Referred by a customer or vet"),
            ("revenue_min", "100000", 15, "Expected revenue 100,000+")]:
        ScoringRule.objects.create(company=company, criterion=crit, value=value, points=pts,
                                   name=name)
    r1 = AssignmentRule.objects.create(company=company, name="Feed additives → feed team",
                                       sequence=10, product_line=fa, team=fa_team)
    r2 = AssignmentRule.objects.create(company=company, name="Vaccines and medicaments in the "
                                                             "Delta", sequence=20,
                                       product_line=vm, team=vm_team)
    r2.regions.set(delta)
    AssignmentRule.objects.create(company=company, name="Feed mills → feed team", sequence=30,
                                  team=fa_team).account_types.set([T["feed-mill"]])
    del r1

    # Accounts -------------------------------------------------------------------
    customers = {p.name: p for p in Partner.objects.for_company(company).filter(
        is_customer=True, parent__isnull=True)}
    for name, (lat, lon) in COORDS.items():
        if name in customers:
            Partner.objects.filter(pk=customers[name].pk).update(latitude=Decimal(str(lat)),
                                                                longitude=Decimal(str(lon)))
    profiles = {}
    for name, tier, potential, sites, competitors, vm_rep, fa_rep in [
            ("Golden Wing Poultry Farms", "A", 2400000, 12, "Two European vaccine brands",
             mona, sara),
            ("Al Amal Layer Farm", "B", 650000, 4, "Local distributor", mona, sara),
            ("Green Valley Dairy", "A", 1800000, 2, "", ahmed, sara),
            ("Delta Fattening Co.", "B", 900000, 3, "", ahmed, None),
            ("Happy Paws Veterinary Clinic", "C", 120000, 1, "", ahmed, None),
            ("El Nour Veterinary Pharmacy", "B", 400000, 1, "", mona, None),
            ("Lake Fish Farms", "C", 300000, 6, "", ahmed, sara),
            ("Sunrise Feed Mill", "A", 3000000, 1, "Imported premix supplier", None, sara),
            ("Upper Egypt Vet Distributors", "B", 1500000, 2, "", mgr, None)]:
        p = customers.get(name)
        if p is None:
            continue
        prof = AccountProfile.objects.create(company=company, partner=p, status="active",
                                             tier=tier, potential=Decimal(potential),
                                             sites=sites, competitors=competitors)
        profiles[name] = prof
        for line, rep in ((vm, vm_rep), (fa, fa_rep)):
            if rep:
                AccountRep.objects.create(account=prof, product_line=line, user=rep)
        for child in p.children.filter(is_company=False):
            KeyPerson.objects.create(account=prof, person=child, role="vet",
                                     influence="influences", is_primary=True)
    gw = customers.get("Golden Wing Poultry Farms")
    if gw:
        owner = Partner.objects.create(company=company, parent=gw, is_company=False,
                                       name="Eng. Hossam Fawzy (fictional)",
                                       job_title="Owner", mobile="+20 100 000 0101",
                                       is_customer=True)
        KeyPerson.objects.create(account=profiles[gw.name], person=owner, role="owner",
                                 influence="decides")
    # Prospects (contacts without purchases yet)
    prospects = {}
    for name, t, region, sp, herd, rep in [
            ("Nile Breeders Hatchery (fictional)", "poultry-farm", "Qalyubia", ["Broilers"],
             200000, mona),
            ("Al Wadi Integrated Poultry (fictional)", "integrator", "Sharqia",
             ["Broilers", "Layers"], 900000, mona),
            ("Mariout Dairy Cooperative (fictional)", "dairy-farm", "Alexandria",
             ["Dairy cattle"], 1400, ahmed),
            ("Tanta Modern Feeds (fictional)", "feed-mill", "Gharbia", ["Broilers"], None,
             sara)]:
        p = Partner.objects.create(company=company, name=name, partner_type=T[t],
                                   region=R[region], country=company.country, herd_size=herd,
                                   salesperson=rep, phone="+20 100 000 0200",
                                   city=region)
        p.species.set([S[x] for x in sp])
        prospects[name] = p
        AccountProfile.objects.create(company=company, partner=p, status="prospect",
                                      tier="A" if herd and herd > 100000 else "B")

    # Leads and opportunities ---------------------------------------------------
    def lead(kind, name, team, owner, stage=None, days_ago=10, products=(), **kw):
        x = services.create_lead(company, mgr, None, False, kind=kind, name=name,
                                 team=team, user=owner, stage=stage,
                                 product_line=team.product_line if team else None, **kw)
        for sku, q in products:
            if sku in P:
                LeadProduct.objects.create(lead=x, product=P[sku], quantity=Decimal(q))
        created = now - timedelta(days=days_ago)
        Lead.objects.filter(pk=x.pk).update(created_at=created, updated_at=created,
                                            assigned_at=created if owner else None)
        x.refresh_from_db()
        services.apply_score(x)
        return x

    # New leads to qualify (some unassigned: assignment rules route them)
    lead("lead", "Hatchery wants a Marek's and ND programme", None, None,
         company_name="Nile Breeders Hatchery (fictional)", contact_name="Dr. Rasha Nabil",
         phone="+20 100 000 0301", region=R["Qalyubia"], account_type=T["poultry-farm"],
         herd_size=200000, source="referral", days_ago=2, species=[S["Broilers"]])
    lead("lead", "Toxin binder enquiry at the poultry show", None, None,
         company_name="Kafr Feed Industries (fictional)", contact_name="Mr. Adel Shawky",
         email="purchasing@kafrfeed.example", region=R["Kafr El Sheikh"],
         account_type=T["feed-mill"], source="exhibition", days_ago=1)
    lead("lead", "Small layer farm asking for IB vaccine prices", vm_team, mona,
         company_name="Om Ali Layers (fictional)", contact_name="Mrs. Nagwa Ali",
         phone="+20 100 000 0302", region=R["Sharqia"], account_type=T["poultry-farm"],
         herd_size=8000, source="phone", days_ago=4, species=[S["Layers"]],
         expected_revenue=Decimal("18000"))
    lead("lead", "Dairy cooperative: mastitis and FMD programme", vm_team, ahmed,
         partner=prospects["Mariout Dairy Cooperative (fictional)"],
         region=R["Alexandria"], account_type=T["dairy-farm"], herd_size=1400, source="visit",
         days_ago=6, species=[S["Dairy cattle"]], expected_revenue=Decimal("160000"))
    # A duplicate of the hatchery lead (same phone) to show merging
    lead("lead", "Nile Breeders – vaccine prices", None, None,
         contact_name="Dr. Rasha Nabil", phone="+20 1000000301", region=R["Qalyubia"],
         source="phone", days_ago=1)
    lead("lead", "Pet clinic chain interested in antiparasitics", vm_team, ahmed,
         company_name="Cairo Pet Care Clinics (fictional)", contact_name="Dr. Karim Sobhy",
         email="karim@petcare.example", region=R["Cairo"], account_type=T["vet-clinic"],
         source="referral", days_ago=12, species=[S["Dogs"], S["Cats"]])

    # Open opportunities across the stages
    opp = []
    for name, team, user, stage, partner, rev, close_in, prods, prio, days in [
            ("Winter ND/IB programme 2026–27", vm_team, mona, st["Proposal sent"],
             gw, 420000, 20, [("VAC-ND-1000", 600), ("VAC-IB-1000", 400)], 3, 25),
            ("Layer flock vaccination – house 3 and 4", vm_team, mona, st["Farm visit / trial"],
             customers.get("Al Amal Layer Farm"), 95000, 35, [("VAC-IB-1000", 150)], 1, 18),
            ("Integrated programme – broilers and layers", vm_team, mona, st["Qualified"],
             prospects["Al Wadi Integrated Poultry (fictional)"], 1250000, 75,
             [("VAC-ND-1000", 1500), ("ANT-ENR-1L", 200)], 3, 9),
            ("FMD booster before winter", vm_team, ahmed, st["Negotiation"],
             customers.get("Green Valley Dairy"), 210000, 10, [("VAC-FMD-50", 4000)], 2, 30),
            ("Fattening season antiparasitic", vm_team, ahmed, st["New"],
             customers.get("Delta Fattening Co."), 60000, 45, [("APR-IVM-50", 300)], 0, 5),
            ("Pharmacy restock – antibiotics", vm_team, mona, st["Proposal sent"],
             customers.get("El Nour Veterinary Pharmacy"), 48000, -6,
             [("ANT-OXY-100", 200), ("ANT-ENR-1L", 30)], 1, 40),
            ("Mycotoxin binder – annual contract", fa_team, sara, fst["Trial running"],
             customers.get("Sunrise Feed Mill"), 780000, 60, [("FAD-TOX-25", 8000)], 2, 22),
            ("Vitamins for layer flocks", fa_team, sara, fst["Samples given"],
             customers.get("Al Amal Layer Farm"), 52000, 40, [("FAD-VIT-1KG", 200)], 0, 8),
            ("Premix trial at the new feed line", fa_team, sara, fst["New"],
             prospects["Tanta Modern Feeds (fictional)"], 300000, 90, [("FAD-TOX-25", 3000)], 1,
             3)]:
        if partner is None:
            continue
        x = lead("opportunity", name, team, user, stage, days, prods, partner=partner,
                 region=partner.region, account_type=partner.partner_type,
                 herd_size=partner.herd_size, expected_revenue=Decimal(rev), priority=prio,
                 expected_close=today + timedelta(days=close_in),
                 source="existing" if partner.is_customer else "visit")
        opp.append(x)

    # Won and lost history (also feeds the purchase-history stand-in)
    history = [
        # partner, team, user, revenue, days ago won (None = lost), lost reason
        ("Golden Wing Poultry Farms", vm_team, mona, 380000, 200, None),
        ("Golden Wing Poultry Farms", vm_team, mona, 150000, 60, None),
        ("Green Valley Dairy", vm_team, ahmed, 175000, 120, None),
        ("Happy Paws Veterinary Clinic", vm_team, ahmed, 22000, 15, None),
        ("Upper Egypt Vet Distributors", vm_team, mgr, 310000, 45, None),
        ("Delta Fattening Co.", vm_team, ahmed, 70000, None, "price"),
        ("Lake Fish Farms", vm_team, ahmed, 40000, None, "no-budget"),
        ("El Nour Veterinary Pharmacy", vm_team, mona, 30000, None, "competitor"),
        ("Al Amal Layer Farm", fa_team, sara, 45000, None, "price"),
        # Sunrise Feed Mill bought every month or two, then stopped: a lapsed customer.
        ("Sunrise Feed Mill", fa_team, sara, 160000, 330, None),
        ("Sunrise Feed Mill", fa_team, sara, 175000, 270, None),
        ("Sunrise Feed Mill", fa_team, sara, 150000, 210, None),
        ("Sunrise Feed Mill", fa_team, sara, 190000, 150, None),
        ("Sunrise Feed Mill", fa_team, sara, 165000, 110, None),
    ]
    for pname, team, user, rev, won_days, reason in history:
        p = customers.get(pname)
        if p is None:
            continue
        stages = Stage.for_team(team, company)
        x = lead("opportunity", f"{p.name.split(' (')[0]} order", team, user,
                 stages.filter(is_won=False).last(), (won_days or 40) + 20,
                 partner=p, region=p.region, account_type=p.partner_type,
                 expected_revenue=Decimal(rev), source="existing")
        if won_days is not None:
            won_stage = stages.filter(is_won=True).first()
            Lead.objects.filter(pk=x.pk).update(stage=won_stage, probability=100,
                                                won_at=now - timedelta(days=won_days),
                                                updated_at=now - timedelta(days=won_days))
        else:
            when = now - timedelta(days=25)
            Lead.objects.filter(pk=x.pk).update(active=False, lost_reason=reasons.get(reason),
                                                probability=0, lost_at=when, updated_at=when)

    # Activities -------------------------------------------------------------------
    def act(t, summary, user, days, partner=None, lead_=None, done=False, outcome="", **kw):
        a = Activity.objects.create(company=company, activity_type=at[t], summary=summary,
                                    user=user, due_date=today + timedelta(days=days),
                                    partner=partner or (lead_.partner if lead_ else None),
                                    lead=lead_, done=done, outcome=outcome, created_by=mgr,
                                    done_at=now + timedelta(days=days) if done else None, **kw)
        return a

    if opp:
        act("call", "Confirm quantities for the winter programme", mona, -3, lead_=opp[0])
        act("visit", "Present the vaccination schedule to the farm vet", mona, 2, lead_=opp[0])
        act("call", "Call about the FMD booster price", ahmed, 0, lead_=opp[3])
        act("meeting", "Negotiation meeting with the owner", ahmed, 3, lead_=opp[3])
        act("task", "Prepare the integrated programme proposal", mona, -1, lead_=opp[2])
        act("visit", "Collect trial results at the mill", sara, 6, lead_=opp[6])
        act("call", "Follow up the pharmacy proposal", mona, -8, lead_=opp[5])
    if gw:
        v = act("visit", "Routine visit – broiler houses 1 to 6", mona, -10, partner=gw,
                done=True, outcome="Flocks in good condition. Farm vet worried about IB "
                                  "pressure this winter; wants the programme by next week. "
                                  "Current supplier late on deliveries.")
        v.products_presented.set([p for s, p in P.items() if s in ("VAC-ND-1000",
                                                                   "VAC-IB-1000")])
        if "DIS-GLU-5L" in P:
            ActivitySample.objects.create(activity=v, product=P["DIS-GLU-5L"], quantity=2)
    # A near-expiry offer waiting for an answer (raises a follow-up reminder)
    pharm = customers.get("El Nour Veterinary Pharmacy")
    if pharm and "ANT-OXY-100" in P:
        a = act("offer", "Offer the short-dated oxytetracycline lot", mona, -8, partner=pharm,
                done=True, outcome="Offered by phone; owner will check his stock.",
                product=P["ANT-OXY-100"], lot_ref="OXY-DEMO-2407",
                lot_expiry=today + timedelta(days=75), offered_qty=Decimal(120),
                offer_price=Decimal("70.00"), offer_outcome=Activity.PENDING)
        Activity.objects.filter(pk=a.pk).update(done_at=now - timedelta(days=8))

    # Today's route (shown first on the rep's "My CRM")
    route = VisitRoute.objects.create(company=company, user=mona,
                                      date=today, region=R["Sharqia"],
                                      start_point="Zagazig office")
    for i, name in enumerate(["Golden Wing Poultry Farms", "El Nour Veterinary Pharmacy",
                              "Al Amal Layer Farm"], start=1):
        p = customers.get(name)
        if p:
            act("visit", f"Visit {p.name}", mona, 0, partner=p, route=route, route_order=i)
    services.order_route(route)

    # Segments and campaigns ----------------------------------------------------
    seg = Segment.objects.create(company=company, name="Poultry farms and integrators",
                                 cold_chain_only=True,
                                 description="Broiler and layer producers able to store "
                                             "vaccines at 2–8 °C")
    seg.account_types.set([T["poultry-farm"], T["integrator"]])
    seg2 = Segment.objects.create(company=company, name="Dairy and beef farms",
                                  description="Ruminant producers")
    seg2.account_types.set([T["dairy-farm"], T["beef-farm"]])
    Segment.objects.create(company=company, name="Lapsed customers", statuses="lapsed",
                           description="Customers who stopped buying")
    camp = Campaign.objects.create(
        company=company, name="Winter ND/IB vaccination season 2026–27", code="WIN-ND-IB",
        kind="vaccination", status=Campaign.ACTIVE, product_line=vm,
        start_date=today - timedelta(days=20), end_date=today + timedelta(days=5),
        owner=users["marketing"], budget=Decimal("60000"), target_revenue=Decimal("1500000"),
        description="Newcastle disease and infectious bronchitis pressure rises in winter. "
                    "Reach every broiler and layer producer in the Delta with a vaccination "
                    "programme before the cold season.")
    camp.segments.set([seg])
    camp.species.set([S["Broilers"], S["Layers"]])
    camp.products.set([p for s, p in P.items() if s in ("VAC-ND-1000", "VAC-IB-1000")])
    services.build_targets(camp, users["marketing"])
    for t in camp.targets.all()[:1]:
        t.status = CampaignTarget.CONTACTED
        t.save()
    if opp:
        Lead.objects.filter(pk__in=[opp[0].pk, opp[2].pk]).update(campaign=camp,
                                                                   source="campaign")
        camp.targets.filter(partner=opp[0].partner).update(status=CampaignTarget.CONVERTED,
                                                           lead=opp[0])
    Campaign.objects.create(
        company=company, name="FMD outbreak response – Beheira (exercise)", kind="outbreak",
        status=Campaign.DRAFT, product_line=vm, start_date=today + timedelta(days=10),
        end_date=today + timedelta(days=50), owner=users["marketing"],
        budget=Decimal("25000"), target_revenue=Decimal("400000")).segments.set([seg2])

    # Targets for this month ----------------------------------------------------
    month = today.replace(day=1)
    for team, user, rev, deals, visits in [(vm_team, None, 1200000, 8, 60),
                                           (vm_team, mona, 600000, 4, 30),
                                           (vm_team, ahmed, 500000, 4, 30),
                                           (fa_team, None, 900000, 3, 25),
                                           (fa_team, sara, 900000, 3, 25)]:
        SalesTarget.objects.create(company=company, team=team, user=user, month=month,
                                   revenue=Decimal(rev), won_deals=deals, visits=visits)
    n = services.assign_unassigned(company, mgr)
    stdout.write(f"CRM demo data: 2 sales teams, {Lead.objects.filter(company=company).count()} "
                 f"leads and opportunities ({n} assigned by rules), 1 running campaign. Log "
                 f"in as salesmgr@, sales@, sales2@, feedrep@ or marketing@{DEMO_DOMAIN}.")
