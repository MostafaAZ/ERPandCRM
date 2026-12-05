"""The redesigned rep screens: quick logging, route check-in, the pipeline
board's quick-add and filters, the record's primary action and timeline,
and the contact links. All names are fictional."""
from datetime import timedelta
from decimal import Decimal

from django.test import Client
from django.utils import timezone

from crm import contact, integrations, record, services
from crm.models import Activity, Lead, LeadProduct

from .base import CrmTestCase


class ContactLinkTests(CrmTestCase):
    def test_whatsapp_number_forms(self):
        self.assertEqual(contact.wa_number("+20 100 111 2222"), "201001112222")
        self.assertEqual(contact.wa_number("00201001112222"), "201001112222")
        self.assertEqual(contact.wa_number("0100 111 2222", "EG"), "201001112222")
        self.assertEqual(contact.wa_number("201001112222", "EG"), "201001112222")
        self.assertEqual(contact.wa_number("0100 111 2222"), "")
        self.assertEqual(contact.wa_number("123"), "")

    def test_links_for_partner(self):
        links = contact.links_for(self.farm)
        self.assertEqual(links["tel"], "tel:+201001112222")
        self.assertEqual(links["wa"], "https://wa.me/201001112222")
        self.assertIn("30.58", links["map"])
        self.assertEqual(contact.tel_href("12"), "")


class QuickLogTests(CrmTestCase):
    def setUp(self):
        self.c = Client()
        self.c.force_login(self.rep1)
        self.opp = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                             partner=self.farm)

    def test_log_without_open_activity_creates_a_done_one_and_follow_up(self):
        follow = timezone.localdate() + timedelta(days=3)
        r = self.c.post("/crm/log/", {"kind": "visit", "lead": self.opp.pk,
                                      "outcome": "Flock looks healthy, wants prices.",
                                      "follow_up": follow.isoformat()})
        self.assertRedirects(r, self.opp.get_absolute_url(), fetch_redirect_response=False)
        done = Activity.objects.get(lead=self.opp, done=True)
        self.assertEqual(done.activity_type, self.visit)
        self.assertEqual(done.partner, self.farm)
        self.assertIn("healthy", done.outcome)
        call = Activity.objects.get(lead=self.opp, done=False)
        self.assertEqual(call.activity_type, self.call)
        self.assertEqual(call.due_date, follow)

    def test_log_completes_the_open_activity_due_today(self):
        planned = services.schedule(self.company, self.rep1, self.visit, "Planned visit",
                                    timezone.localdate(), self.rep1, lead=self.opp)
        self.c.post("/crm/log/", {"kind": "visit", "lead": self.opp.pk, "outcome": "Done."})
        planned.refresh_from_db()
        self.assertTrue(planned.done)
        self.assertEqual(Activity.objects.filter(lead=self.opp).count(), 1)

    def test_outcome_is_required_and_form_renders(self):
        r = self.c.get(f"/crm/log/?kind=call&partner={self.farm.pk}")
        self.assertContains(r, "What happened?")
        r = self.c.post("/crm/log/", {"kind": "call", "partner": self.farm.pk, "outcome": ""})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Activity.objects.exists())

    def test_next_must_stay_on_site(self):
        r = self.c.post("/crm/log/", {"kind": "call", "partner": self.farm.pk,
                                      "outcome": "Note.", "next": "https://example.org/"})
        self.assertEqual(r.url, f"/crm/accounts/{self.farm.pk}/")


class CheckinTests(CrmTestCase):
    def test_checkin_records_time_and_position_once(self):
        a = services.schedule(self.company, self.rep1, self.visit, "Stop",
                              timezone.localdate(), self.rep1, partner=self.farm)
        c = Client()
        c.force_login(self.rep1)
        c.post(f"/crm/activities/{a.pk}/checkin/", {"lat": "30.5801234", "lon": "31.5"})
        a.refresh_from_db()
        self.assertIsNotNone(a.checked_in_at)
        self.assertEqual(a.checkin_lat, Decimal("30.580123"))
        first = a.checked_in_at
        c.post(f"/crm/activities/{a.pk}/checkin/", {"lat": "1", "lon": "1"})
        a.refresh_from_db()
        self.assertEqual(a.checked_in_at, first)

    def test_checkin_without_position_and_by_other_rep(self):
        a = services.schedule(self.company, self.rep1, self.visit, "Stop",
                              timezone.localdate(), self.rep1, partner=self.farm)
        other = Client()
        other.force_login(self.feed_rep)
        r = other.post(f"/crm/activities/{a.pk}/checkin/", {"lat": "x"})
        self.assertIn(r.status_code, (403, 404))
        c = Client()
        c.force_login(self.rep1)
        c.post(f"/crm/activities/{a.pk}/checkin/", {"lat": "999", "lon": "0"})
        a.refresh_from_db()
        self.assertIsNotNone(a.checked_in_at)
        self.assertIsNone(a.checkin_lat)


class PipelineBoardTests(CrmTestCase):
    def setUp(self):
        self.mine = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                              name="Rep one deal", expected_revenue=Decimal("1000"))
        self.theirs = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep2,
                                name="Rep two deal", expected_revenue=Decimal("3000"))

    def board(self, user, query=""):
        c = Client()
        c.force_login(user)
        return c.get(f"/crm/pipeline/?team={self.vm_team.pk}{query}")

    def test_rep_sees_own_deals_by_default_and_team_on_request(self):
        r = self.board(self.rep1)
        self.assertEqual(r.context["scope"], "mine")
        self.assertContains(r, "Rep one deal")
        self.assertNotContains(r, "Rep two deal")
        r = self.board(self.rep1, "&scope=team")
        self.assertContains(r, "Rep two deal")
        self.assertEqual(r.context["board_total"], Decimal("4000"))

    def test_manager_defaults_to_team_and_cards_flag_missing_next_step(self):
        services.schedule(self.company, self.rep1, self.call, "Late call",
                          timezone.localdate() - timedelta(days=2), self.rep1, lead=self.mine)
        r = self.board(self.manager)
        self.assertEqual(r.context["scope"], "team")
        cards = {x.pk: x for col in r.context["columns"] for x in col["items"]}
        self.assertTrue(cards[self.mine.pk].next_late)
        self.assertTrue(cards[self.theirs.pk].no_next)
        first = r.context["columns"][0]
        self.assertEqual(first["count"], 2)

    def test_quick_add_matches_account_and_assigns_member(self):
        c = Client()
        c.force_login(self.rep1)
        c.post("/crm/pipeline/add/", {"stage": self.stages[1].pk, "team": self.vm_team.pk,
                                       "customer": "test poultry farm", "amount": "2,500",
                                       "next": "/crm/pipeline/?scope=mine"})
        x = Lead.objects.get(partner=self.farm)
        self.assertEqual(x.stage, self.stages[1])
        self.assertEqual(x.user, self.rep1)
        self.assertEqual(x.expected_revenue, Decimal("2500"))
        self.assertEqual(x.kind, Lead.OPPORTUNITY)

    def test_quick_add_refuses_won_stage_and_empty_form(self):
        c = Client()
        c.force_login(self.rep1)
        n = Lead.objects.count()
        c.post("/crm/pipeline/add/", {"stage": self.stages[2].pk, "team": self.vm_team.pk,
                                       "name": "Should not exist"})
        c.post("/crm/pipeline/add/", {"stage": self.stages[0].pk, "team": self.vm_team.pk})
        self.assertEqual(Lead.objects.count(), n)


class RecordTests(CrmTestCase):
    def test_primary_action_follows_the_stage(self):
        x = self.lead(team=self.vm_team, user=self.rep1)
        self.assertEqual(record.primary_action(x, [], None, True)["key"], "qualify")
        self.assertIsNone(record.primary_action(x, [], None, False))
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                      partner=self.farm)
        self.assertEqual(record.primary_action(o, [], None, True)["key"], "schedule")
        act = services.schedule(self.company, self.rep1, self.visit, "Visit",
                                timezone.localdate(), self.rep1, lead=o)
        self.assertEqual(record.primary_action(o, [], act, True)["key"], "log")
        services.set_stage(o, self.stages[1], self.rep1)
        LeadProduct.objects.create(lead=o, product=self.vaccine, quantity=1)
        self.assertEqual(record.primary_action(o, [], act, True)["key"], "quotation")
        quote = {"is_quotation": True, "is_order": False}
        self.assertEqual(record.primary_action(o, [quote], act, True)["key"], "won")

    def test_timeline_and_counts(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                      partner=self.farm)
        a = services.schedule(self.company, self.rep1, self.visit, "Visit",
                              timezone.localdate(), self.rep1, lead=o)
        services.mark_done(a, self.rep1, "Talked to the vet.")
        services.schedule(self.company, self.rep1, self.call, "Call back",
                          timezone.localdate() + timedelta(days=2), self.rep1, lead=o)
        acts = list(o.activities.select_related("activity_type", "user"))
        ctx = record.lead_context(o, acts, True)
        self.assertEqual(ctx["counts"]["activities"], 2)
        self.assertEqual(ctx["counts"]["open_activities"], 1)
        self.assertEqual(ctx["next_act"].summary, "Call back")
        kinds = {i["kind"] for i in ctx["timeline"]}
        self.assertIn("activity", kinds)
        whens = [i["when"] for i in ctx["timeline"]]
        self.assertEqual(whens, sorted(whens, reverse=True))

    def test_documents_are_empty_without_sales_orders(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, partner=self.farm)
        self.assertEqual(list(integrations.opportunity_documents(o)), [])
        self.assertIsInstance(list(integrations.customer_orders(self.company, self.farm)), list)


class RecordPagesTests(CrmTestCase):
    def test_opportunity_and_account_pages_show_the_new_blocks(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                      partner=self.farm)
        c = Client()
        c.force_login(self.rep1)
        r = c.get(o.get_absolute_url())
        self.assertContains(r, "Schedule visit")
        self.assertContains(r, "https://wa.me/201001112222")
        self.assertContains(r, "Log visit")
        r = c.get(f"/crm/accounts/{self.farm.pk}/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, o.number)
        self.assertContains(r, "tel:+201001112222")
        r = c.get("/crm/my/")
        self.assertEqual(r.status_code, 200)
