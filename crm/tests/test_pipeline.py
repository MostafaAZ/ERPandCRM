from decimal import Decimal

from crm import services
from crm.models import Lead, ScoringRule
from crm.services import CrmError

from .base import CrmTestCase


class StageProbabilityTests(CrmTestCase):
    def test_opportunity_starts_in_first_stage_with_its_probability(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1)
        self.assertEqual(o.stage, self.stages[0])
        self.assertEqual(o.probability, 10)
        self.assertTrue(o.number.startswith("CRM/"))

    def test_team_with_own_stages_uses_them(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.fa_team, user=self.feed_rep)
        self.assertEqual(o.stage, self.fa_stages[0])
        with self.assertRaises(CrmError):
            services.set_stage(o, self.stages[1], self.manager)

    def test_stage_change_updates_probability_and_won(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                      partner=self.farm)
        services.set_stage(o, self.stages[1], self.rep1)
        self.assertEqual(o.probability, 50)
        self.assertIsNotNone(o.stage_changed_at)
        services.set_stage(o, self.stages[2], self.rep1)
        self.assertEqual(o.probability, 100)
        self.assertEqual(o.status, "won")
        self.assertTrue(o.is_won)
        services.set_stage(o, self.stages[1], self.rep1)
        self.assertIsNone(o.won_at)
        self.assertEqual(o.probability, 50)

    def test_manual_probability_survives_stage_change_until_reset(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1)
        services.set_probability(o, 35, self.rep1)
        services.set_stage(o, self.stages[1], self.rep1)
        self.assertEqual(o.probability, 35)
        services.restore_auto_probability(o, self.rep1)
        self.assertEqual(o.probability, 50)
        with self.assertRaises(CrmError):
            services.set_probability(o, 100, self.rep1)
        with self.assertRaises(CrmError):
            services.set_probability(o, 120, self.rep1)

    def test_moving_a_lead_makes_it_an_opportunity(self):
        x = self.lead(team=self.vm_team)
        services.set_stage(x, self.stages[1], self.manager)
        self.assertEqual(x.kind, Lead.OPPORTUNITY)
        self.assertIsNotNone(x.converted_at)

    def test_won_marks_customer_and_lost_restore(self):
        from contacts.models import Partner
        prospect = Partner.objects.create(company=self.company, name="Prospect Farm",
                                          is_company=True)
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, partner=prospect)
        services.mark_won(o, self.manager)
        prospect.refresh_from_db()
        self.assertTrue(prospect.is_customer)
        self.assertEqual(prospect.crm_profile.status, "active")

        o2 = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team)
        with self.assertRaises(CrmError):
            services.mark_lost(o2, None, self.manager)
        services.mark_lost(o2, self.price, self.manager, "Too expensive")
        self.assertEqual(o2.status, "lost")
        self.assertEqual(o2.probability, 0)
        with self.assertRaises(CrmError):
            services.set_stage(o2, self.stages[1], self.manager)
        services.restore(o2, self.manager)
        self.assertEqual(o2.status, "open")
        self.assertEqual(o2.probability, 10)

    def test_stage_change_by_drag_and_drop_endpoint(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1)
        c = self.client_for("sales")
        r = c.post(f"/crm/leads/{o.pk}/stage/", {"stage": self.stages[1].pk},
                   HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["probability"], 50)
        r = c.post(f"/crm/leads/{o.pk}/stage/", {"stage": self.fa_stages[0].pk},
                   HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 400)

    def test_rep_cannot_move_another_reps_opportunity(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.fa_team, user=self.feed_rep)
        r = self.client_for("sales").post(f"/crm/leads/{o.pk}/stage/",
                                          {"stage": self.fa_stages[1].pk})
        self.assertIn(r.status_code, (403, 404))
        o.refresh_from_db()
        self.assertEqual(o.stage, self.fa_stages[0])

    def test_other_company_cannot_see_lead(self):
        from core.testing import make_company, make_user
        other = make_company("Other Co")
        u = make_user(other, "sales_manager", email="mgr@other.test")
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team)
        from django.test import Client
        c = Client()
        c.force_login(u)
        self.assertEqual(c.get(f"/crm/leads/{o.pk}/").status_code, 404)


class ScoringTests(CrmTestCase):
    def test_rules_add_up_and_cap_at_100(self):
        ScoringRule.objects.create(company=self.company, criterion="account_type",
                                   value="poultry-farm", points=30)
        ScoringRule.objects.create(company=self.company, criterion="herd_min", value="10000",
                                   points=25)
        ScoringRule.objects.create(company=self.company, criterion="has_phone", points=10)
        ScoringRule.objects.create(company=self.company, criterion="revenue_min",
                                   value="100000", points=40, is_active=False)
        x = self.lead(account_type=self.farm_type, herd_size=20000, phone="0100",
                      expected_revenue=Decimal("200000"))
        self.assertEqual(x.score, 65)
        self.assertEqual(len(x.score_detail), 3)
        self.assertEqual(services.grade(x.score, self.company), "warm")
        ScoringRule.objects.create(company=self.company, criterion="source", value="referral",
                                   points=60)
        x.source = "referral"
        x.save()
        services.apply_score(x)
        x.refresh_from_db()
        self.assertEqual(x.score, 100)
        self.assertEqual(services.grade(x.score, self.company), "hot")

    def test_products_and_existing_customer(self):
        from crm.models import LeadProduct
        ScoringRule.objects.create(company=self.company, criterion="has_products", points=15)
        ScoringRule.objects.create(company=self.company, criterion="existing_customer",
                                   points=20)
        x = self.lead(partner=self.farm)
        self.assertEqual(x.score, 20)
        LeadProduct.objects.create(lead=x, product=self.vaccine, quantity=10)
        self.assertEqual(services.apply_score(x), 35)

    def test_cold_lead_and_invalid_rule(self):
        from django.core.exceptions import ValidationError
        x = self.lead()
        self.assertEqual(x.score, 0)
        self.assertEqual(services.grade(0, self.company), "cold")
        bad = ScoringRule(company=self.company, criterion="herd_min", value="many", points=5)
        with self.assertRaises(ValidationError):
            bad.full_clean()
