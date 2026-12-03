from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner
from crm import integrations, services
from crm.models import (AccountProfile, AccountRep, Campaign, CampaignTarget, Lead,
                        LeadProduct, Segment)

from .base import CrmTestCase


class CampaignTests(CrmTestCase):
    def setUp(self):
        self.mill = Partner.objects.create(company=self.company, name="Test Mill",
                                           is_company=True, is_customer=True,
                                           partner_type=self.mill_type, region=self.giza)
        self.prospect = Partner.objects.create(company=self.company, name="Prospect Farm",
                                               is_company=True, partner_type=self.farm_type,
                                               region=self.giza, cold_chain_capable=True)
        AccountProfile.objects.create(company=self.company, partner=self.prospect,
                                      status="prospect")
        Partner.objects.create(company=self.company, name="Vendor", is_company=True,
                               is_vendor=True, partner_type=self.farm_type)

    def test_segment_filters(self):
        seg = Segment.objects.create(company=self.company, name="Farms")
        seg.account_types.set([self.farm_type])
        self.assertEqual(set(services.segment_accounts(seg)), {self.farm, self.prospect})
        seg.statuses = "prospect"
        seg.save()
        self.assertEqual(list(services.segment_accounts(seg)), [self.prospect])
        seg.statuses, seg.cold_chain_only = "", True
        seg.save()
        self.assertEqual(list(services.segment_accounts(seg)), [self.prospect])
        seg2 = Segment.objects.create(company=self.company, name="Giza customers",
                                      customers_only=True)
        seg2.regions.set([self.giza])
        self.assertEqual(list(services.segment_accounts(seg2)), [self.mill])

    def test_targets_activities_opportunities_and_results(self):
        prof = services.ensure_profile(self.farm)
        AccountRep.objects.create(account=prof, product_line=self.vm, user=self.rep2)
        seg = Segment.objects.create(company=self.company, name="Farms")
        seg.account_types.set([self.farm_type])
        today = timezone.localdate()
        camp = Campaign.objects.create(company=self.company, name="Winter ND",
                                       kind="vaccination", status=Campaign.ACTIVE,
                                       product_line=self.vm, start_date=today,
                                       end_date=today, owner=self.users["marketing"],
                                       target_revenue=Decimal("10000"))
        camp.segments.set([seg])
        self.assertEqual(services.build_targets(camp, self.manager), 2)
        self.assertEqual(services.build_targets(camp, self.manager), 0)
        t = camp.targets.get(partner=self.farm)
        self.assertEqual(t.user, self.rep2)  # the account's vaccine rep
        n = services.campaign_activities(camp, camp.targets.all(), self.call, self.manager)
        self.assertEqual(n, 2)
        services.campaign_opportunities(camp, [t], self.manager)
        t.refresh_from_db()
        self.assertIsNotNone(t.lead)
        self.assertEqual(t.lead.campaign, camp)
        self.assertEqual(t.lead.team, self.vm_team)
        services.mark_won(t.lead, self.manager)
        res = services.campaign_results(camp)
        self.assertEqual(res["targets"], 2)
        self.assertEqual(res["activities"], 2)
        self.assertEqual(res["won"], 1)
        self.assertEqual(res["opportunities"], 1)
        r = self.client_for("marketing").get(camp.get_absolute_url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Winter ND")

    def test_campaign_reminder_when_ending_with_untouched_targets(self):
        from core import reminders
        from core.models import Reminder
        today = timezone.localdate()
        camp = Campaign.objects.create(company=self.company, name="Ending",
                                       status=Campaign.ACTIVE, start_date=today,
                                       end_date=today + timezone.timedelta(days=3),
                                       owner=self.manager)
        CampaignTarget.objects.create(campaign=camp, partner=self.farm)
        reminders.generate(self.company, notify=False)
        r = Reminder.objects.get(key=f"crm-campaign-{camp.pk}")
        self.assertTrue(r.visible_to(self.users["marketing"]))


class IntegrationTests(CrmTestCase):
    def test_stubs_before_merge(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, partner=self.farm)
        LeadProduct.objects.create(lead=o, product=self.vaccine, quantity=3,
                                   price_unit=Decimal("450"))
        lines = integrations.quotation_lines(o)
        self.assertEqual(len(lines), 1)
        if not integrations.erp_available("sales"):
            with self.assertRaises(integrations.IntegrationUnavailable):
                integrations.create_quotation(o, self.manager)
            r = self.client_for("sales_manager").post(f"/crm/leads/{o.pk}/quotation/")
            self.assertEqual(r.status_code, 302)
        if not integrations.erp_available("inventory"):
            self.assertEqual(list(integrations.near_expiry_lots(self.company)), [])
        self.assertEqual(len(integrations.status_summary()), 3)

    def test_purchase_history_stand_in(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, partner=self.farm,
                      expected_revenue=Decimal("2500"))
        LeadProduct.objects.create(lead=o, product=self.vaccine, quantity=4)
        services.mark_won(o, self.manager)
        s = integrations.customer_sales_summary(self.company, self.farm)
        if s["source"] == "crm":
            self.assertEqual(s["orders_12m"], 1)
            self.assertEqual(s["revenue_12m"], Decimal("2500"))
            self.assertEqual(s["top_products"][0][0], self.vaccine)
            self.assertEqual(s["last_order_date"], timezone.localdate())
