from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner
from core import reminders
from core.models import Notification, Reminder
from crm import hooks, integrations, services
from crm.models import (AccountProfile, Activity, ActivityPlan, ActivityPlanStep, Lead,
                        VisitRoute)
from crm.services import CrmError

from .base import CrmTestCase


class ActivityTests(CrmTestCase):
    def test_schedule_defaults_and_done_suggests_next(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1,
                      partner=self.farm)
        a = services.schedule(self.company, self.rep1, self.visit, lead=o)
        self.assertEqual(a.due_date, timezone.localdate() + timedelta(days=1))
        self.assertEqual(a.partner, self.farm)
        self.assertEqual(a.summary, "Visit")
        self.assertEqual(services.mark_done(a, self.rep1, "Saw the flock"), self.call)
        self.assertTrue(a.done)
        with self.assertRaises(CrmError):
            services.mark_done(a, self.rep1)

    def test_offer_needs_account_and_product(self):
        from django.core.exceptions import ValidationError
        a = Activity(company=self.company, activity_type=self.offer, summary="Offer",
                     user=self.rep1, due_date=timezone.localdate())
        with self.assertRaises(ValidationError):
            a.full_clean()
        a.partner, a.product = self.farm, self.vaccine
        a.full_clean()

    def test_plan_assigns_owner_and_leader(self):
        plan = ActivityPlan.objects.create(company=self.company, name="Onboarding")
        ActivityPlanStep.objects.create(plan=plan, activity_type=self.visit, summary="Visit",
                                        days_after=0)
        ActivityPlanStep.objects.create(plan=plan, activity_type=self.call, summary="Joint",
                                        days_after=7, assign_to=ActivityPlanStep.LEADER)
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1)
        acts = services.launch_plan(plan, self.manager, lead=o)
        self.assertEqual([a.user for a in acts], [self.rep1, self.manager])
        self.assertEqual(acts[1].due_date - acts[0].due_date, timedelta(days=7))
        with self.assertRaises(CrmError):
            services.launch_plan(plan, self.manager)

    def test_route_is_ordered_by_distance(self):
        far = Partner.objects.create(company=self.company, name="Far", is_company=True,
                                     latitude=Decimal("31.20"), longitude=Decimal("29.90"))
        near = Partner.objects.create(company=self.company, name="Near", is_company=True,
                                      latitude=Decimal("30.60"), longitude=Decimal("31.40"))
        route = VisitRoute.objects.create(company=self.company, user=self.rep1,
                                          date=timezone.localdate())
        for i, p in enumerate([self.farm, far, near], start=1):
            Activity.objects.create(company=self.company, activity_type=self.visit,
                                    summary=p.name, user=self.rep1, partner=p, route=route,
                                    route_order=i, due_date=route.date)
        names = [s.partner.name for s in services.order_route(route)]
        self.assertEqual(names, ["Test Poultry Farm", "Near", "Far"])
        self.assertGreater(services.route_distance(services.order_route(route)), 100)

    def test_rep_sees_only_own_activities(self):
        mine = services.schedule(self.company, self.rep1, self.call, "Mine")
        other = services.schedule(self.company, self.feed_rep, self.call, "Other")
        c = self.client_for("sales")
        r = c.get("/crm/activities/")
        self.assertContains(r, "Mine")
        self.assertNotContains(r, "Other")
        self.assertIn(c.get(f"/crm/activities/{other.pk}/").status_code, (403, 404))
        r = c.post(f"/crm/activities/{mine.pk}/done/", {"outcome": "Done"})
        self.assertEqual(r.status_code, 302)
        mine.refresh_from_db()
        self.assertTrue(mine.done)


class ReminderTests(CrmTestCase):
    def keys(self):
        reminders.generate(self.company, notify=False)
        return set(Reminder.objects.filter(company=self.company, status=Reminder.OPEN)
                   .values_list("key", flat=True))

    def test_overdue_activities_per_rep_for_manager_and_resolved(self):
        a = services.schedule(self.company, self.rep1, self.call, "Late call",
                              due_date=timezone.localdate() - timedelta(days=3))
        key = f"crm-overdue-{self.rep1.pk}"
        self.assertIn(key, self.keys())
        r = Reminder.objects.get(key=key)
        self.assertTrue(r.visible_to(self.manager))
        self.assertFalse(r.visible_to(self.users["warehouse"]))
        self.assertIn("1 overdue", r.title)
        services.mark_done(a, self.rep1)
        self.assertNotIn(key, self.keys())
        self.assertEqual(Reminder.objects.get(key=key).status, Reminder.RESOLVED)

    def test_daily_job_notifies_rep_and_task_shows(self):
        services.schedule(self.company, self.rep1, self.call, "Late call",
                          due_date=timezone.localdate() - timedelta(days=1))
        hooks.crm_daily(self.company)
        self.assertTrue(Notification.objects.filter(user=self.rep1,
                                                    message__contains="overdue").exists())

    def test_pending_offer_follow_up(self):
        a = services.schedule(self.company, self.rep1, self.offer, "Offer lot",
                              partner=self.farm, product=self.vaccine, lot_ref="L1",
                              lot_expiry=timezone.localdate() + timedelta(days=60))
        services.mark_done(a, self.rep1)
        self.assertEqual(a.offer_outcome, Activity.PENDING)
        self.assertNotIn(f"crm-offer-{a.pk}", self.keys())
        Activity.objects.filter(pk=a.pk).update(done_at=self.days_ago(6))
        self.assertIn(f"crm-offer-{a.pk}", self.keys())
        self.assertEqual(Reminder.objects.get(key=f"crm-offer-{a.pk}").priority, "high")
        Activity.objects.filter(pk=a.pk).update(offer_outcome=Activity.ACCEPTED)
        self.assertNotIn(f"crm-offer-{a.pk}", self.keys())

    def test_stale_opportunity(self):
        o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, user=self.rep1)
        self.assertNotIn("crm-stale-opportunities", self.keys())
        Lead.objects.filter(pk=o.pk).update(updated_at=self.days_ago(30))
        self.assertIn("crm-stale-opportunities", self.keys())
        services.schedule(self.company, self.rep1, self.call, lead=o)
        self.assertNotIn("crm-stale-opportunities", self.keys())

    def _sales_order(self, days_ago):
        """A confirmed ERP sales order for the farm, ``days_ago`` days old."""
        from inventory.models import Warehouse
        from inventory.services import create_warehouse
        from sales.models import SaleOrder
        from sales.services import create_order

        if not Warehouse.objects.for_company(self.company).exists():
            create_warehouse(self.company, "Main", "MAIN")
        so = create_order(self.company, self.farm,
                          [{"product": self.vaccine, "quantity": Decimal("1"),
                            "price_unit": Decimal("1000")}],
                          date_order=timezone.localdate() - timedelta(days=days_ago))
        SaleOrder.objects.filter(pk=so.pk).update(state=SaleOrder.SALE)
        return so

    def test_lapsed_customer_from_erp_sales(self):
        """After the merge, purchase history comes from ERP sales orders."""
        self.farm.is_customer = True
        self.farm.save(update_fields=["is_customer"])
        for days in (300, 250, 200, 150):
            self._sales_order(days)
        self.assertEqual(integrations.customer_sales_summary(self.company,
                                                             self.farm)["source"], "erp")
        self.assertIn("crm-lapsed-customers", self.keys())
        services.ensure_profile(self.farm)
        hooks.crm_daily(self.company)
        self.assertEqual(AccountProfile.objects.get(partner=self.farm).status, "lapsed")
        # Fewer orders in the last 12 months alone does not make it active.
        from sales.models import SaleOrder
        SaleOrder.objects.filter(customer=self.farm, date_order__lt=timezone.localdate()
                                 - timedelta(days=260)).delete()
        hooks.crm_daily(self.company)
        self.assertEqual(AccountProfile.objects.get(partner=self.farm).status, "lapsed")
        # A new order clears it.
        self._sales_order(0)
        self.assertNotIn("crm-lapsed-customers", self.keys())
        hooks.crm_daily(self.company)
        self.assertEqual(AccountProfile.objects.get(partner=self.farm).status, "active")

    def test_lapsed_customer_from_won_history_without_erp(self):
        """The stand-in from won opportunities still works when the ERP sales
        app is not installed."""
        from unittest import mock

        with mock.patch.object(integrations, "_service", return_value=None):
            for days in (300, 250, 200, 150):
                o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, partner=self.farm,
                              expected_revenue=Decimal("1000"))
                Lead.objects.filter(pk=o.pk).update(won_at=self.days_ago(days),
                                                    stage=self.stages[2])
            self.assertIn("crm-lapsed-customers", self.keys())
            o = self.lead(kind=Lead.OPPORTUNITY, team=self.vm_team, partner=self.farm)
            services.mark_won(o, self.manager)
            self.assertNotIn("crm-lapsed-customers", self.keys())


class DoneButtonTests(CrmTestCase):
    def test_manager_gets_done_button_on_reps_activity(self):
        a = services.schedule(self.company, self.rep1, self.call, "Rep call")
        done_url = f"/crm/activities/{a.pk}/done/"
        self.assertContains(self.client_for("sales_manager").get("/crm/activities/"), done_url)
        self.assertContains(self.client_for("sales").get("/crm/activities/"), done_url)
        self.assertNotContains(self.client_for("management").get("/crm/activities/"),
                               done_url)
