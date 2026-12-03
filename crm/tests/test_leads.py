from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile

from contacts.models import Partner
from crm import importers, services
from crm.models import (Activity, AssignmentRule, CampaignTarget, Campaign, Lead, LeadProduct,
                        TeamMember)
from crm.services import CrmError

from .base import CrmTestCase


class AssignmentTests(CrmTestCase):
    def test_rule_by_product_line_and_region_balances_load(self):
        a = self.lead(auto_assign=True, product_line=self.vm, region=self.sharqia)
        b = self.lead(auto_assign=True, product_line=self.vm, region=self.sharqia)
        self.assertEqual(a.team, self.vm_team)
        self.assertEqual({a.user, b.user}, {self.rep1, self.rep2})
        self.assertIsNotNone(a.assigned_at)

    def test_member_regions_limit_who_gets_the_lead(self):
        for _ in range(3):
            x = self.lead(auto_assign=True, product_line=self.vm, region=self.giza)
            self.assertEqual(x.user, self.rep2)

    def test_no_rule_matches_leaves_lead_unassigned(self):
        x = self.lead(auto_assign=True, product_line=self.vm)  # no region
        self.assertIsNone(x.user)
        self.assertIsNone(x.team)

    def test_first_matching_rule_wins_and_feed_team_gets_its_own_stage(self):
        x = self.lead(auto_assign=True, kind=Lead.OPPORTUNITY, product_line=self.fa,
                      region=self.sharqia)
        self.assertEqual(x.team, self.fa_team)
        self.assertEqual(x.user, self.feed_rep)
        self.assertEqual(x.stage, self.fa_stages[0])

    def test_min_score_and_fixed_user(self):
        AssignmentRule.objects.all().delete()
        AssignmentRule.objects.create(company=self.company, name="Hot only", min_score=50,
                                      team=self.vm_team, user=self.manager)
        x = self.lead(auto_assign=True)
        self.assertIsNone(x.user)
        x.score = 60
        self.assertIsNotNone(services.assign(x, self.manager))
        self.assertEqual(x.user, self.manager)

    def test_capacity_and_auto_assign_off(self):
        TeamMember.objects.filter(user=self.rep1).update(auto_assign=False)
        TeamMember.objects.filter(user=self.rep2).update(max_open=1)
        a = self.lead(auto_assign=True, product_line=self.vm, region=self.sharqia)
        b = self.lead(auto_assign=True, product_line=self.vm, region=self.sharqia)
        self.assertEqual(a.user, self.rep2)
        self.assertIsNone(b.user)
        self.assertEqual(b.team, self.vm_team)

    def test_assign_unassigned_and_existing_owner_kept(self):
        self.lead(product_line=self.vm, region=self.sharqia)
        owned = self.lead(product_line=self.vm, region=self.sharqia, user=self.rep1,
                          team=self.vm_team)
        self.assertEqual(services.assign_unassigned(self.company, self.manager), 1)
        self.assertIsNone(services.assign(owned, self.manager))


class ConversionTests(CrmTestCase):
    def test_convert_creating_customer_and_contact(self):
        x = self.lead(company_name="New Hatchery Co", contact_name="Dr. Test Person",
                      email="vet@hatchery.example", phone="0100 000 0001",
                      region=self.sharqia, account_type=self.farm_type, herd_size=50000,
                      species=[self.broilers], team=self.vm_team, user=self.rep1)
        services.convert(x, self.rep1, "create")
        x.refresh_from_db()
        self.assertEqual(x.kind, Lead.OPPORTUNITY)
        self.assertEqual(x.stage, self.stages[0])
        p = x.partner
        self.assertEqual(p.name, "New Hatchery Co")
        self.assertTrue(p.is_company and p.is_customer)
        self.assertEqual(p.salesperson, self.rep1)
        self.assertEqual(p.herd_size, 50000)
        self.assertEqual(list(p.species.all()), [self.broilers])
        self.assertEqual(p.children.get().name, "Dr. Test Person")
        self.assertEqual(p.crm_profile.status, "prospect")

    def test_convert_linking_existing_customer_found_by_phone(self):
        x = self.lead(contact_name="Someone", phone="0100-111-2222", team=self.vm_team)
        self.assertIn(self.farm, services.matching_partners(x))
        n = Partner.objects.count()
        services.convert(x, self.manager, "link", partner=self.farm)
        self.assertEqual(Partner.objects.count(), n)
        self.assertEqual(x.partner, self.farm)
        self.assertTrue(Partner.objects.get(pk=self.farm.pk).crm_profile)

    def test_convert_rules(self):
        x = self.lead()
        with self.assertRaises(CrmError):
            services.convert(x, self.manager, "link")
        o = self.lead(kind=Lead.OPPORTUNITY)
        with self.assertRaises(CrmError):
            services.convert(o, self.manager, "none")

    def test_convert_with_merge_through_screen(self):
        x = self.lead(company_name="Dup Farm", team=self.vm_team, user=self.rep1)
        dup = self.lead(company_name="dup farm", description="Second enquiry")
        c = self.client_for("sales")
        self.assertEqual(c.get(f"/crm/leads/{x.pk}/convert/").status_code, 200)
        r = c.post(f"/crm/leads/{x.pk}/convert/", {"action": "none", "team": self.vm_team.pk,
                                                    "user": self.rep1.pk,
                                                    "merge_with": [dup.pk]})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and
                         r.context["form"].errors)
        x.refresh_from_db()
        dup.refresh_from_db()
        self.assertEqual(x.kind, Lead.OPPORTUNITY)
        self.assertEqual(dup.merged_into, x)
        self.assertIn("Second enquiry", x.description)


class MergeTests(CrmTestCase):
    def test_duplicates_found_by_phone_email_company_partner(self):
        a = self.lead(phone="+20 100 555 6666")
        b = self.lead(phone="01005556666")
        c = self.lead(email="A@x.example")
        d = self.lead(email="a@x.example")
        e = self.lead(partner=self.farm)
        f = self.lead(partner=self.farm)
        self.assertEqual(list(services.find_duplicates(a)), [b])
        self.assertEqual(list(services.find_duplicates(c)), [d])
        self.assertEqual(list(services.find_duplicates(e)), [f])

    def test_merge_keeps_opportunity_and_moves_everything(self):
        lead = self.lead(company_name="Farm X", phone="0100", description="first",
                         expected_revenue=Decimal("1000"))
        opp = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                        expected_revenue=Decimal("5000"))
        LeadProduct.objects.create(lead=lead, product=self.vaccine, quantity=5)
        LeadProduct.objects.create(lead=opp, product=self.vaccine, quantity=2)
        LeadProduct.objects.create(lead=lead, product=self.premix, quantity=1)
        act = Activity.objects.create(company=self.company, activity_type=self.call,
                                      summary="Call", user=self.rep1, lead=lead,
                                      due_date="2026-01-01")
        camp = Campaign.objects.create(company=self.company, name="C", owner=self.manager,
                                       start_date="2026-01-01", end_date="2026-02-01")
        t = CampaignTarget.objects.create(campaign=camp, partner=self.farm, lead=lead)
        master = services.merge([lead, opp], self.manager)
        self.assertEqual(master, opp)
        self.assertEqual(master.company_name, "Farm X")
        self.assertEqual(master.expected_revenue, Decimal("5000"))
        self.assertEqual(master.products.count(), 2)
        act.refresh_from_db()
        t.refresh_from_db()
        self.assertEqual((act.lead, t.lead), (opp, opp))
        lead.refresh_from_db()
        self.assertEqual(lead.status, "merged")
        self.assertIn("first", master.description)

    def test_merge_leads_keeps_oldest_and_lead_into_opportunity_kind(self):
        a = self.lead()
        b = self.lead()
        Lead.objects.filter(pk=b.pk).update(created_at=self.days_ago(5))
        b.refresh_from_db()
        self.assertEqual(services.merge([a, b], self.manager), b)
        c = self.lead()
        d = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team)
        m = services.merge([c, d], self.manager, master=c)
        self.assertEqual(m.kind, Lead.OPPORTUNITY)
        self.assertEqual(m.stage, self.stages[0])

    def test_merge_rules(self):
        a = self.lead()
        with self.assertRaises(CrmError):
            services.merge([a], self.manager)
        b = self.lead()
        services.mark_lost(b, self.price, self.manager)
        with self.assertRaises(CrmError):
            services.merge([a, b], self.manager)


class ImportTests(CrmTestCase):
    CSV = ("title,company,contact,phone,region,business_type,species,herd_size,product_line,"
           "expected_revenue,expected_close\n"
           "Layer farm,Imported Farm,Dr. A,0100 222 3333,Sharqia,poultry-farm,Broilers,"
           "12000,vm,25000,2027-01-15\n"
           "Bad row,Other,,,Nowhere,,,lots,,abc,31/31/2027\n"
           "Again,Test Poultry Farm,Dr. B,+20 100 111 2222,Sharqia,,,,vm,,\n")

    def test_parse_validates_rows(self):
        f = SimpleUploadedFile("leads.csv", self.CSV.encode())
        rows, errors = importers.parse(self.company, f)
        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["errors"], [])
        self.assertTrue(rows[1]["errors"])
        fields = importers.to_fields(rows[0]["data"])
        self.assertEqual(fields["region_id"], self.sharqia.pk)
        self.assertEqual(fields["product_line_id"], self.vm.pk)
        self.assertEqual(fields["herd_size"], 12000)

    def test_import_through_screen_assigns_and_skips_bad_rows(self):
        c = self.client_for("sales_manager")
        r = c.post("/crm/leads/import/", {"file": SimpleUploadedFile(
            "leads.csv", self.CSV.encode()), "kind": "lead", "skip_duplicates": ""})
        self.assertEqual(r.status_code, 200)
        r = c.post("/crm/leads/import/", {"confirm": "1"})
        self.assertEqual(r.status_code, 302)
        imported = Lead.objects.filter(company=self.company)
        self.assertEqual(imported.count(), 2)
        x = imported.get(company_name="Imported Farm")
        self.assertEqual(x.team, self.vm_team)
        self.assertIsNotNone(x.user)

    def test_template_download(self):
        r = self.client_for("sales").get("/crm/leads/import/?template=1")
        self.assertEqual(r["Content-Type"], "text/csv")
        self.assertIn(b"company", r.content)
