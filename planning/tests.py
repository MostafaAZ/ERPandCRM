import io
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from accounting import services as A
from contacts.models import Partner
from core.models import Region
from core.testing import FoundationTestCase
from inventory import services as I
from inventory.models import Lot, Quant
from products.models import Product, ProductCategory, ProductRegistration
from purchase.models import PurchaseOrder, VendorPrice

from . import forecasting
from . import services as S
from .models import Forecast, ForecastProduct, HistoryImport, PurchasePlan, PurchasePlanLine, SalesHistory

TODAY = timezone.localdate


class ForecastingMethodTests(FoundationTestCase):
    def test_method_depends_on_history(self):
        self.assertEqual(forecasting.choose_method(30), "seasonal_es")
        self.assertEqual(forecasting.choose_method(8), "moving_avg")
        self.assertEqual(forecasting.choose_method(3), "manual")

    def test_moving_average_and_mape(self):
        method, fc = forecasting.forecast([10, 10, 10, 10, 20, 20, 20, 20], 3)
        self.assertEqual(method, "moving_avg")
        self.assertAlmostEqual(fc[0], 16.6667, places=3)
        self.assertAlmostEqual(forecasting.mape([100, 200], [110, 180]), 10.0)
        self.assertIsNone(forecasting.mape([0, 0], [1, 1]))

    def test_seasonal_follows_the_season(self):
        season = [100, 100, 300, 300, 100, 100, 100, 100, 100, 100, 100, 100]
        method, fc = forecasting.forecast(season * 3, 12)
        self.assertEqual(method, "seasonal_es")
        self.assertGreater(fc[2], fc[0] * 2)  # the peak months come back


class PlanningTestCase(FoundationTestCase):
    def setUp(self):
        A.install_chart(self.company, "eg")
        self.wh = I.create_warehouse(self.company, "Main", "MN")
        cat = ProductCategory.objects.create(name="Additives")
        self.product = Product.objects.create(
            company=self.company, sku="ADD-1", name="Feed Additive", category=cat,
            uom=self.unit, shelf_life_days=365, standard_cost=10, list_price=20)
        ProductRegistration.objects.create(product=self.product, country=self.company.country,
                                           registration_no="R1",
                                           expiry_date=TODAY() + timedelta(days=900))
        self.vendor = Partner.objects.create(company=self.company, name="Mill Co",
                                             is_vendor=True, country=self.company.country)
        self.vp = VendorPrice.objects.create(company=self.company, vendor=self.vendor,
                                             product=self.product, price=10,
                                             currency=self.company.currency, min_qty=500,
                                             order_multiple=100, lead_time_days=30)
        self.region = Region.objects.create(country=self.company.country, name="Giza",
                                            aliases="El Giza")
        self.buyer, self.gm = self.users["procurement"], self.users["gm"]

    def history(self, months=24, qty=100):
        start = S.add_months(TODAY().replace(day=1), -months)
        SalesHistory.objects.bulk_create([SalesHistory(
            company=self.company, period=S.add_months(start, i), region=self.region,
            product=self.product, quantity=qty) for i in range(months)])

    def stock(self, qty, expiry_days):
        lot = Lot.objects.create(company=self.company, product=self.product,
                                 name=f"L{expiry_days}",
                                 expiry_date=TODAY() + timedelta(days=expiry_days))
        Quant.objects.create(company=self.company, product=self.product, lot=lot,
                             location=self.wh.stock_location, quantity=qty)
        return lot


class ImportTests(PlanningTestCase):
    def upload(self, text):
        return SimpleUploadedFile("history.csv", text.encode())

    def test_preview_then_confirm_with_region_mapping(self):
        imp = S.stage_import(self.company, self.buyer, self.upload(
            "Date,Area,Customer,Product,Qty\n"
            "2026-01-15,el giza,Clinic A,ADD-1,40\n"
            "2026-02-03,Upper Region,Clinic B,[ADD-1] Feed Additive,25\n"
            "2026-02-03,Giza,Clinic B,UNKNOWN,5\n"
            "bad,Giza,Clinic B,ADD-1,5\n"))
        self.assertEqual((imp.rows_accepted, imp.rows_rejected, imp.rows_corrected), (2, 2, 1))
        self.assertFalse(SalesHistory.objects.exists())  # nothing saved before confirming
        self.assertEqual(S.unknown_regions(imp), ["Upper Region"])
        with self.assertRaises(ValidationError):
            S.confirm_import(self.buyer, imp)
        S.confirm_import(self.buyer, imp, {"Upper Region": self.region})
        self.assertEqual(SalesHistory.objects.count(), 2)
        self.assertEqual(SalesHistory.objects.get(quantity=40).period.isoformat(), "2026-01-01")
        self.region.refresh_from_db()
        self.assertIn("Upper Region", self.region.aliases)  # remembered for next time

    def test_required_columns(self):
        with self.assertRaises(ValidationError):
            S.stage_import(self.company, self.buyer, self.upload("Customer,Qty\nA,1\n"))


class ForecastTests(PlanningTestCase):
    def test_generate_with_flags(self):
        self.history(24)
        other = Product.objects.create(company=self.company, sku="ADD-2", name="New Additive",
                                       uom=self.unit, category=self.product.category)
        SalesHistory.objects.create(company=self.company, period=S.add_months(
            TODAY().replace(day=1), -2), product=other, quantity=10)
        fc = S.generate_forecast(self.company, self.buyer, horizon=6)
        main = fc.products.get(product=self.product)
        self.assertEqual(main.method, ForecastProduct.SEASONAL)
        self.assertEqual(main.lines.count(), 6)
        self.assertAlmostEqual(float(main.total), 600, delta=1)
        new = fc.products.get(product=other)
        self.assertTrue(new.insufficient_history)
        S.set_manual_estimate(self.buyer, new, 15, "Launch plan")
        self.assertEqual(new.total, 90)
        with self.assertRaises(ValidationError):
            S.set_manual_estimate(self.buyer, new, 15, "")

    def test_no_history(self):
        with self.assertRaises(ValidationError):
            S.generate_forecast(self.company, self.buyer)


class PlanTests(PlanningTestCase):
    def plan(self):
        self.history(24)
        fc = S.generate_forecast(self.company, self.buyer, horizon=6)
        return S.build_plan(self.buyer, fc, "Q1")

    def test_stock_near_expiry_is_excluded(self):
        self.stock(200, expiry_days=400)  # sells long before near expiry
        self.stock(300, expiry_days=100)  # 100/month: only part sells in time
        usable, excluded = S.usable_stock(self.company, self.product, 100)
        self.assertEqual(usable + excluded, 500)
        self.assertGreater(excluded, 0)
        Lot.objects.filter(name="L400").update(hold=Lot.BLOCKED)
        usable2, _ = S.usable_stock(self.company, self.product, 100)
        self.assertEqual(usable2, usable - 200)

    def test_moq_rounding_and_surplus(self):
        plan = self.plan()
        ln = plan.lines.get()
        # 30 days lead time + 3 months cover ≈ 398.7, plus 30 days safety ≈ 98.7 → 498.
        self.assertEqual(ln.recommended_qty, 498)
        self.assertEqual(ln.rounded_qty, 500)
        self.assertEqual(ln.moq_surplus_qty, 2)
        self.assertEqual(ln.moq_surplus_value, 20)
        self.assertEqual(ln.vendor, self.vendor)

    def test_override_needs_reason_and_approval_flow(self):
        plan = self.plan()
        ln = plan.lines.get()
        with self.assertRaises(ValidationError):
            S.override_line(self.buyer, ln, 700, "")
        S.override_line(self.buyer, ln, 700, "Tender expected")
        S.submit_plan(self.buyer, plan)
        with self.assertRaises(ValidationError):  # locked once submitted
            S.override_line(self.buyer, ln, 600, "x")
        with self.assertRaises(ValidationError):  # only the GM decides
            S.decide_plan(self.buyer, plan, {})
        with self.assertRaises(ValidationError):  # sending back needs a comment
            S.decide_plan(self.gm, plan, {ln.pk: (PurchasePlanLine.RETURNED, "")})
        S.decide_plan(self.gm, plan, {ln.pk: (PurchasePlanLine.RETURNED, "Too much")})
        self.assertEqual(plan.state, PurchasePlan.RETURNED)
        S.override_line(self.buyer, ln, 600, "Tender smaller")
        S.submit_plan(self.buyer, plan)
        S.decide_plan(self.gm, plan, {})
        self.assertEqual(plan.state, PurchasePlan.APPROVED)

    def test_rfqs_from_approved_plan(self):
        plan = self.plan()
        with self.assertRaises(ValidationError):
            S.create_rfqs(self.buyer, plan)
        S.submit_plan(self.buyer, plan)
        S.decide_plan(self.gm, plan, {})
        [po] = S.create_rfqs(self.buyer, plan, self.wh)
        self.assertEqual(po.state, PurchaseOrder.RFQ)
        self.assertEqual(po.lines.get().quantity, 500)
        self.assertEqual(po.lines.get().plan_ref, plan.name)
        plan.refresh_from_db()
        self.assertEqual(plan.state, PurchasePlan.ORDERED)
        self.assertEqual(plan.lines.get().purchase_line.order, po)

    def test_open_orders_reduce_the_need(self):
        from purchase import services as P
        po = P.create_rfq(self.company, self.vendor, [{"product": self.product,
                                                       "quantity": 300}],
                          user=self.buyer, warehouse=self.wh)
        P.confirm_order(self.buyer, po)
        ln = self.plan().lines.get()
        self.assertEqual(ln.open_po_qty, 300)
        self.assertEqual(ln.recommended_qty, 198)


class ScreenTests(PlanningTestCase):
    def test_pages_render(self):
        plan = TestHelpers.approved_plan(self)
        fc = plan.forecast
        fp = fc.products.first()
        imp = S.stage_import(self.company, self.buyer, SimpleUploadedFile(
            "h.csv", b"Month,Year,Product,Quantity,Region\nJan,2026,ADD-1,5,Nowhere\n"))
        self.assert_nav_pages_render(["purchase"])
        for role in ("procurement", "gm"):
            c = self.client_for(role)
            for url in [fc.get_absolute_url(), f"{fc.get_absolute_url()}?export=xlsx",
                        f"/planning/forecasts/{fc.pk}/product/{fp.pk}/", plan.get_absolute_url(),
                        f"{plan.get_absolute_url()}?export=xlsx", "/planning/accuracy/?months=12",
                        "/planning/accuracy/?export=xlsx"]:
                with self.subTest(role=role, url=url):
                    self.assertEqual(c.get(url).status_code, 200)
        c = self.client_for("procurement")
        for url in ["/planning/history/import/", "/planning/history/template/",
                    "/planning/forecasts/new/", imp.get_absolute_url()]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)
        self.assertEqual(self.client_for("sales").get("/planning/plans/").status_code, 403)

    def test_plan_through_screens(self):
        self.history(24)
        c = self.client_for("procurement")
        r = c.post("/planning/forecasts/new/", {"horizon": 6, "category": ""})
        self.assertEqual(r.status_code, 302)
        fc = Forecast.objects.get()
        c.post(fc.get_absolute_url(), {"period_label": "Q1"})
        plan = PurchasePlan.objects.get()
        ln = plan.lines.get()
        c.post(plan.get_absolute_url(), {"action": f"override-{ln.pk}", f"qty_{ln.pk}": "600",
                                         f"reason_{ln.pk}": "Tender"})
        ln.refresh_from_db()
        self.assertEqual(ln.final_qty, 600)
        c.post(plan.get_absolute_url(), {"action": "submit"})
        self.client_for("gm").post(plan.get_absolute_url(), {
            "action": "decide", f"state_{ln.pk}": "approved", f"comment_{ln.pk}": ""})
        c.post(plan.get_absolute_url(), {"action": "rfqs", "warehouse": self.wh.pk})
        plan.refresh_from_db()
        self.assertEqual(plan.state, PurchasePlan.ORDERED)

    def test_import_through_screens(self):
        c = self.client_for("procurement")
        f = io.BytesIO(b"Date,Product,Quantity,Region\n2026-03-01,ADD-1,7,Giza\n")
        f.name = "h.csv"
        r = c.post("/planning/history/import/", {"file": f})
        imp = HistoryImport.objects.get()
        self.assertRedirects(r, imp.get_absolute_url())
        c.post(imp.get_absolute_url(), {"action": "confirm"})
        self.assertEqual(SalesHistory.objects.get().quantity, 7)


class TestHelpers:
    @staticmethod
    def approved_plan(tc):
        tc.history(24)
        fc = S.generate_forecast(tc.company, tc.buyer, horizon=6)
        plan = S.build_plan(tc.buyer, fc, "Q1")
        S.submit_plan(tc.buyer, plan)
        S.decide_plan(tc.gm, plan, {})
        return plan

