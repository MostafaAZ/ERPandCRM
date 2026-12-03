"""Smoke test: every CRM screen renders for every role, exports download,
and the main create forms work."""
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from core import registry
from crm import services
from crm.access import VIEW_ROLES
from crm.models import (AccountProfile, Activity, ActivityPlan, Campaign, CampaignTarget, KeyPerson,
                        Lead, LeadProduct, SalesTarget, Segment, VisitRoute)
from crm.reports import REPORTS

from .base import CrmTestCase


class ScreenTests(CrmTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        c, today = cls.company, timezone.localdate()
        cls.lead_ = services.create_lead(c, cls.manager, None, False, name="Open lead",
                                         company_name="Lead Farm", team=cls.vm_team,
                                         user=cls.rep1, region=cls.sharqia)
        cls.opp = services.create_lead(c, cls.manager, None, False, kind=Lead.OPPORTUNITY,
                                       name="Open opp", partner=cls.farm, team=cls.vm_team,
                                       user=cls.rep1, expected_revenue=Decimal("9000"),
                                       expected_close=today + timedelta(days=20))
        LeadProduct.objects.create(lead=cls.opp, product=cls.vaccine, quantity=2)
        won = services.create_lead(c, cls.manager, None, False, kind=Lead.OPPORTUNITY,
                                   name="Won", partner=cls.farm, team=cls.vm_team,
                                   user=cls.rep1, expected_revenue=Decimal("5000"))
        services.mark_won(won, cls.manager)
        lost = services.create_lead(c, cls.manager, None, False, kind=Lead.OPPORTUNITY,
                                    name="Lost", team=cls.vm_team, user=cls.rep1)
        services.mark_lost(lost, cls.price, cls.manager)
        prof = services.ensure_profile(cls.farm)
        from contacts.models import Partner
        person = Partner.objects.create(company=c, parent=cls.farm, name="Farm Vet")
        cls.person = KeyPerson.objects.create(account=prof, person=person, role="vet")
        cls.act = services.schedule(c, cls.rep1, cls.visit, "Visit farm", lead=cls.opp,
                                    due_date=today - timedelta(days=1))
        cls.route = VisitRoute.objects.create(company=c, user=cls.rep1, date=today)
        cls.act.route = cls.route
        cls.act.save()
        offer = services.schedule(c, cls.rep1, cls.offer, "Offer", partner=cls.farm,
                                  product=cls.vaccine, lot_ref="L-9")
        services.mark_done(offer, cls.rep1)
        cls.seg = Segment.objects.create(company=c, name="All farms")
        cls.camp = Campaign.objects.create(company=c, name="Season", status=Campaign.ACTIVE,
                                           product_line=cls.vm, start_date=today,
                                           end_date=today + timedelta(days=30),
                                           owner=cls.manager)
        cls.camp.segments.set([cls.seg])
        CampaignTarget.objects.create(campaign=cls.camp, partner=cls.farm, user=cls.rep1)
        cls.plan = ActivityPlan.objects.create(company=c, name="Plan")
        SalesTarget.objects.create(company=c, team=cls.vm_team, user=cls.rep1,
                                   month=today.replace(day=1), revenue=Decimal("10000"))
        cls.member = cls.vm_team.members.first()

    def urls(self):
        n = lambda name, *a: reverse("crm:" + name, args=a)  # noqa: E731
        out = [n(x) for x in [
            "home", "pipeline", "leads", "opportunities", "lead_new", "lead_import", "merge",
            "accounts", "account_new", "activities", "activity_new", "calendar", "routes",
            "route_new", "campaigns", "campaign_new", "segments", "segment_new", "teams",
            "team_new", "reports", "briefing", "settings", "plans", "plan_new",
            "product_lines", "product_lines_new", "stages", "stages_new", "targets",
            "targets_new", "assignment_rules", "assignment_rules_new", "scoring_rules",
            "scoring_rules_new", "activity_types", "activity_types_new"]]
        lp, op, fp = self.lead_.pk, self.opp.pk, self.farm.pk
        out += [n("lead_detail", lp), n("lead_detail", op), n("lead_edit", op),
                n("lead_products", op), n("lead_lost", op), n("lead_convert", lp),
                n("lead_merge", lp), n("account_detail", fp), n("account_edit", fp),
                n("person_new", fp), n("person_edit", fp, self.person.pk),
                n("activity_edit", self.act.pk), n("activity_done", self.act.pk),
                n("route_detail", self.route.pk), n("campaign_detail", self.camp.pk),
                n("campaign_edit", self.camp.pk), n("segment_detail", self.seg.pk),
                n("segment_edit", self.seg.pk), n("team_detail", self.vm_team.pk),
                n("team_edit", self.vm_team.pk), n("member_new", self.vm_team.pk),
                n("member_edit", self.vm_team.pk, self.member.pk),
                n("plan_edit", self.plan.pk), n("product_lines_edit", self.vm.pk),
                n("stages_edit", self.stages[0].pk),
                n("activities") + "?show=overdue", n("activities") + "?show=done",
                n("calendar") + "?view=month", n("leads") + "?unassigned=1",
                n("opportunities") + "?stale=1", n("pipeline") + f"?team={self.fa_team.pk}"]
        out += [n("report", k) for k in REPORTS]
        return out

    def test_every_screen_every_role(self):
        urls = self.urls()
        for role, user in self.users.items():
            c = self.client_for(role)
            for url in urls:
                with self.subTest(role=role, url=url):
                    code = c.get(url).status_code
                    self.assertIn(code, (200, 302, 403, 404))
                    if not user.has_role(*VIEW_ROLES):
                        self.assertIn(code, (302, 403))
        # Those with full CRM rights see everything.
        for role in ("admin", "sales_manager"):
            c = self.client_for(role)
            for url in urls:
                with self.subTest(role=role, url=url):
                    self.assertEqual(c.get(url).status_code, 200)

    def test_rep_sees_own_records(self):
        c = self.client_for("sales")
        for url in [self.opp.get_absolute_url(), self.lead_.get_absolute_url(),
                    reverse("crm:account_detail", args=[self.farm.pk]),
                    reverse("crm:route_detail", args=[self.route.pk])]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)

    def test_nav_pages_render(self):
        self.assert_nav_pages_render(["crm"])

    def test_crm_nav_registered(self):
        self.assertIn("crm", registry.NAV)
        self.assertIn("marketing", registry.ROLES)

    def test_exports(self):
        c = self.client_for("sales_manager")
        for url in [reverse("crm:report", args=[k]) for k in REPORTS] + [
                reverse("crm:briefing")]:
            with self.subTest(url=url):
                r = c.get(url + "?export=xlsx")
                self.assertEqual(r.status_code, 200)
                self.assertIn("spreadsheet", r["Content-Type"])
                r = c.get(url + "?export=pdf")
                self.assertEqual(r["Content-Type"], "application/pdf")
                self.assertTrue(r.content.startswith(b"%PDF"))

    def test_search_and_home(self):
        from django.test import RequestFactory
        from crm.hooks import search_crm
        req = RequestFactory().get("/")
        req.user, req.company = self.rep1, self.company
        self.assertTrue(any("Open opp" in r.label for r in search_crm(req, "Open opp")))
        req.user = self.users["warehouse"]
        self.assertEqual(search_crm(req, "Open opp"), [])
        r = self.client_for("sales").get("/crm/", follow=True)
        self.assertContains(r, "Visit farm")


class FormTests(CrmTestCase):
    def test_rep_creates_lead_and_it_is_assigned(self):
        c = self.client_for("sales")
        r = c.post(reverse("crm:lead_new"), {
            "kind": "lead", "name": "Walk-in enquiry", "company_name": "Walk-in Farm",
            "region": self.giza.pk, "product_line": self.vm.pk, "priority": 1,
            "source": "phone", "expected_revenue": "0"})
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
        x = Lead.objects.get(name="Walk-in enquiry")
        self.assertEqual(x.created_by, self.rep1)

    def test_lead_needs_a_customer_or_name(self):
        r = self.client_for("sales_manager").post(reverse("crm:lead_new"), {
            "kind": "lead", "name": "Nothing", "priority": 0, "source": "phone",
            "expected_revenue": "0"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Lead.objects.filter(name="Nothing").exists())

    def test_activity_form_and_offer_validation(self):
        c = self.client_for("sales")
        today = timezone.localdate().isoformat()
        r = c.post(reverse("crm:activity_new"), {
            "activity_type": self.offer.pk, "summary": "Offer", "due_date": today,
            "user": self.rep1.pk})
        self.assertEqual(r.status_code, 200)
        r = c.post(reverse("crm:activity_new"), {
            "activity_type": self.call.pk, "summary": "Call the farm", "due_date": today,
            "user": self.rep1.pk, "partner": self.farm.pk})
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
        self.assertTrue(Activity.objects.filter(summary="Call the farm").exists())

    def test_campaign_and_segment_forms(self):
        c = self.client_for("marketing")
        r = c.post(reverse("crm:segment_new"), {"name": "Big farms", "min_herd_size": 1000})
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
        seg = Segment.objects.get(name="Big farms")
        today = timezone.localdate()
        r = c.post(reverse("crm:campaign_new"), {
            "name": "Spring", "kind": "seasonal", "status": "draft",
            "start_date": today.isoformat(), "end_date": (today - timedelta(days=1)).isoformat(),
            "owner": self.users["marketing"].pk, "budget": "0", "target_revenue": "0",
            "segments": [seg.pk]})
        self.assertEqual(r.status_code, 200)  # ends before it starts
        self.assertFalse(Campaign.objects.filter(name="Spring").exists())

    def test_account_edit_saves_profile_and_partner(self):
        c = self.client_for("sales_manager")
        url = reverse("crm:account_edit", args=[self.farm.pk])
        form = c.get(url).context["form"]
        data = {k: v for k, v in form.initial.items() if v is not None and not hasattr(v, "all")}
        data = {k: (v.pk if hasattr(v, "pk") else v) for k, v in data.items()}
        data.update(status="active", tier="A", herd_size=12345, potential="500000",
                    sites=3, visit_interval_days=14)
        prefix = "reps"
        data.update({f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0})
        r = c.post(url, data)
        self.assertEqual(r.status_code, 302, r.context and (r.context["form"].errors))
        self.farm.refresh_from_db()
        self.assertEqual(self.farm.herd_size, 12345)
        self.assertEqual(AccountProfile.objects.get(partner=self.farm).tier, "A")

    def test_manager_only_settings(self):
        self.assertEqual(self.client_for("sales").get(reverse("crm:stages_new")).status_code,
                         403)
        r = self.client_for("sales_manager").post(reverse("crm:stages_new"), {
            "name": "Trial", "sequence": 15, "probability": 30, "team": self.vm_team.pk})
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
