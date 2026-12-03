from decimal import Decimal
from unittest import mock

from django.core.cache import cache

from core.registry import REMINDERS
from inventory import services as I
from inventory.models import NearExpiryOffer
from inventory.tests import InventoryTestCase, days

from . import ai
from . import services as S
from . import story as ST


class ReportingTestCase(InventoryTestCase):
    """Drug at cost 10: lot A (100, expires in 60 days) and lot B (100, in
    400 days); 50 delivered (FEFO from A)."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.receive(self.drug, [("A", 100, days(60)), ("B", 100, days(400))])
        self.deliver(self.drug, 50)


class KpiTests(ReportingTestCase):
    def test_value_at_risk_and_projected_unsold(self):
        rows = S.value_at_risk(self.company)
        self.assertEqual([r["lot"].name for r in rows], ["A"])
        r = rows[0]
        self.assertEqual(r["qty"], 50)
        self.assertEqual(r["value"], Decimal("500.00"))
        # 50 sold over 12 months -> ~4 more sell in the 30 sellable days left.
        self.assertEqual(r["unsold_qty"], 46)
        self.assertEqual(r["unsold_value"], Decimal("460.00"))

    def test_expired_stock_is_all_at_risk(self):
        lot = self.lot("A")
        lot.expiry_date = days(-3)
        lot.save()
        r = S.value_at_risk(self.company)[0]
        self.assertTrue(r["expired"])
        self.assertEqual(r["unsold_qty"], 50)

    def test_sell_through_and_days_of_cover(self):
        start, end = S.period(90)
        row = next(r for r in S.stock_health(self.company, start, end) if r["product"] ==
                   self.drug)
        self.assertEqual(row["sold"], 50)
        self.assertEqual(row["on_hand"], 150)
        self.assertEqual(row["sell_through"], Decimal("25.0"))
        self.assertEqual(row["cover"], 270)  # 150 / (50 / 90 days)

    def test_returns_reduce_sales(self):
        delivery = self.deliver(self.drug, 10)
        ml = delivery.moves.get().lines.get()
        ret = I.create_return(self.user, delivery, [(ml, Decimal(4))])
        I.validate_picking(self.user, ret)
        start, end = S.period(30)
        self.assertEqual(S.sold_qty(self.company, start, end)[self.drug.pk], 56)

    def test_write_off_value_and_recovered_share(self):
        scrap = I.request_scrap(self.user, self.company, self.drug, 4,
                                self.wh.stock_location, reason=self.reason, lot=self.lot("B"))
        start, end = S.period(30)
        self.assertEqual(S.write_offs(self.company, start, end), [])  # pending: not counted
        I.approve_scrap(self.users["gm"], scrap)
        I.approve_scrap(self.users["qa"], scrap)
        I.record_offer(self.users["sales"], self.lot("A"), self.customer, 10,
                       outcome=NearExpiryOffer.ACCEPTED)
        data = S.executive(self.company, 30)
        k = {x.key: x.value for x in data["kpis"]}
        self.assertEqual(k["writeoff"], Decimal("40.00"))
        self.assertEqual(k["recovered"], Decimal("100.00"))
        self.assertEqual(k["recovered_share"], Decimal("71.4"))  # 100 / (100 + 40)

    def test_figures_are_company_scoped(self):
        from core.testing import make_company
        other = make_company("Other Co")
        self.assertEqual(S.value_at_risk(other), [])
        self.assertEqual(S.stock_value_total(other), 0)
        data = S.executive(other)
        self.assertEqual({k.key: k.value for k in data["kpis"]}["stock"], 0)

    def test_ageing_bands_add_up_to_stock_value(self):
        total = sum(v for _, v in S.ageing(self.company))
        self.assertEqual(total, Decimal("1500.00"))


class StoryTests(ReportingTestCase):
    def test_every_dashboard_has_a_story_with_a_basis(self):
        for key, fn in S.DASHBOARDS.items():
            data = fn(self.company)
            for p, _ in ST.PERSPECTIVES:
                st = ST.summarise(data, p)
                self.assertTrue(st["summary"])
                self.assertEqual(st["source"], "rules")
                for r in st["recommendations"]:
                    self.assertTrue(r["basis"])

    def test_unsold_stock_leads_to_an_offer_recommendation(self):
        st = ST.summarise(S.executive(self.company), "ceo")
        self.assertTrue(any("lot A" in r["text"] for r in st["recommendations"]))

    def test_perspective_follows_role(self):
        self.assertEqual(ST.default_perspective(self.users["finance"]), "cfo")
        self.assertEqual(ST.default_perspective(self.users["gm"]), "gm")
        self.assertEqual(ST.default_perspective(self.users["management"]), "ceo")

    def test_reminder_when_projected_unsold_is_material(self):
        specs = [s for fn in REMINDERS for s in fn(self.company) if s.key == "reporting-unsold"]
        self.assertEqual(len(specs), 1)
        self.assertIn("management", specs[0].roles)


class AiTests(ReportingTestCase):
    REPLY = {"summary": "Claude summary", "findings": ["f"], "impacts": ["i"],
             "recommendations": [{"text": "r", "basis": "b"}], "risks": ["x"]}

    def test_payload_has_currency_and_no_customer_names(self):
        body = ai.payload(S.executive(self.company), self.company)
        self.assertEqual(body["currency"], self.company.currency.code)
        self.assertNotIn(self.customer.name, str(body))
        self.assertTrue(body["kpis"])

    def test_button_hidden_without_key(self):
        with mock.patch.object(ai, "available", return_value=False):
            r = self.client_for("gm").get("/reporting/")
        self.assertNotContains(r, "Ask Claude")
        self.assertContains(r, "no Anthropic API key")

    def test_analysis_replaces_built_in_text_and_is_cached(self):
        c = self.client_for("gm")
        with mock.patch.object(ai, "available", return_value=True), \
                mock.patch.object(ai, "_call", return_value=dict(self.REPLY)) as call:
            r = c.post("/reporting/", {"action": "ai", "p": "gm", "days": "90"})
            self.assertContains(r, "Claude summary")
            self.assertContains(r, "Written by Claude")
            c.post("/reporting/", {"action": "ai", "p": "gm", "days": "90"})
        self.assertEqual(call.call_count, 1)

    def test_arabic_request_asks_for_arabic(self):
        with mock.patch.object(ai, "available", return_value=True), \
                mock.patch.object(ai, "_call", return_value=dict(self.REPLY)) as call:
            ai.analyse(S.executive(self.company), self.company, "ceo", "ar")
        self.assertIn("Arabic", call.call_args[0][0])

    def test_error_keeps_built_in_analysis(self):
        with mock.patch.object(ai, "available", return_value=True), \
                mock.patch.object(ai, "_call", side_effect=ai.AIUnavailable("Claude is busy")):
            r = self.client_for("gm").post("/reporting/", {"action": "ai"})
        self.assertContains(r, "Claude is busy")
        self.assertContains(r, "Built-in analysis")

    def test_other_roles_cannot_run_it(self):
        with mock.patch.object(ai, "available", return_value=True), \
                mock.patch.object(ai, "_call", return_value=dict(self.REPLY)) as call:
            self.client_for("inventory").post("/reporting/stock/", {"action": "ai"})
        call.assert_not_called()


class ScreenTests(ReportingTestCase):
    def test_access_by_role(self):
        self.assertEqual(self.client_for("sales").get("/reporting/").status_code, 403)
        self.assertEqual(self.client_for("warehouse").get("/reporting/stock/").status_code, 403)
        self.assertEqual(self.client_for("qa").get("/reporting/write-offs/").status_code, 200)

    def test_exports(self):
        c = self.client_for("management")
        for url in ("/reporting/", "/reporting/stock/", "/reporting/write-offs/"):
            for fmt, ctype in (("xlsx", "spreadsheetml"), ("pdf", "pdf")):
                r = c.get(f"{url}?export={fmt}&days=30")
                self.assertEqual(r.status_code, 200)
                self.assertIn(ctype, r["Content-Type"])

    def test_every_screen_for_every_role(self):
        """Smoke test: every menu link of every app, for every role, in
        English and in Arabic."""
        self.assert_nav_pages_render()
        self.assert_nav_pages_render(language="ar")

    def test_arabic_interface(self):
        c = self.client_for("management")
        c.cookies["django_language"] = "ar"
        r = c.get("/reporting/")
        self.assertContains(r, 'dir="rtl"')
        self.assertContains(r, "الموجز التنفيذي")   # page title
        self.assertContains(r, "القيمة المعرّضة للخطر")  # KPI label
        r = c.get("/planning/plans/")
        self.assertContains(r, "خطط الشراء")   # list screen title from table_view
