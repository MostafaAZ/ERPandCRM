from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from accounting import services as A
from accounting.models import Invoice, JournalItem
from contacts.models import LicenceType, Partner, PartnerLicence
from core.models import BusinessRule
from core.testing import FoundationTestCase
from inventory import services as I
from inventory.models import Lot, MoveLine, Picking, QualityCheck
from products.models import Product, ProductCategory, ProductRegistration

from . import services as S
from .models import CustomerTerms, Pricelist, PricelistItem, SaleOrder

TODAY = timezone.localdate


class SalesTestCase(FoundationTestCase):
    def setUp(self):
        A.install_chart(self.company, "eg")
        self.rep = self.users["sales"]
        self.wh = I.create_warehouse(self.company, "Main", "MN")
        self.cat = ProductCategory.objects.create(name="Vaccines", is_regulated=True)
        self.vaccine = Product.objects.create(
            company=self.company, sku="V1", name="Vaccine", category=self.cat, uom=self.unit,
            storage="refrigerated", shelf_life_days=540, standard_cost=50, list_price=100,
            min_shelf_life_on_sale_days=90)
        ProductRegistration.objects.create(product=self.vaccine, country=self.company.country,
                                           registration_no="R1",
                                           expiry_date=TODAY() + timedelta(days=500))
        self.lt = LicenceType.objects.create(name="Vet trade licence", required_to_buy=True)
        self.customer = Partner.objects.create(
            company=self.company, name="Farm Co", is_customer=True,
            country=self.company.country, cold_chain_capable=True)
        PartnerLicence.objects.create(partner=self.customer, licence_type=self.lt, number="L1",
                                      expiry_date=TODAY() + timedelta(days=300),
                                      status=PartnerLicence.VERIFIED)
        self.lot = self.stock(200, 400, "GOOD")

    def stock(self, qty, days, name):
        r = I.create_picking(self.company, Picking.RECEIPT, self.wh,
                             [{"product": self.vaccine, "quantity": qty, "price_unit": 50}])
        I.set_receipt_lots(r.moves.get(), [{"lot_name": name, "quantity": qty,
                                            "expiry_date": TODAY() + timedelta(days=days)}])
        I.validate_picking(None, r)
        qc = QualityCheck.objects.get(picking=r)
        I.inspect(self.users["qa"], qc, approved=qty, rejected=0)
        return Lot.objects.get(name=name)

    def order(self, qty=10, **kw):
        return S.create_order(self.company, self.customer,
                              [{"product": self.vaccine, "quantity": qty, **kw}], user=self.rep,
                              warehouse=self.wh)

    def acc(self, code):
        agg = JournalItem.objects.filter(account__company=self.company, account__code=code,
                                         entry__state="posted").aggregate(d=Sum("debit"),
                                                                          c=Sum("credit"))
        return (agg["d"] or 0) - (agg["c"] or 0)

    def deliver(self, so):
        p = Picking.objects.get(moves__sale_line__order=so, state=Picking.READY,
                                kind=Picking.DELIVERY)
        p.cold_chain_checked = True
        p.save()
        I.validate_picking(self.users["warehouse"], p)
        return p


class PricingTests(SalesTestCase):
    def test_pricelist_rules(self):
        pl = Pricelist.objects.create(company=self.company, name="Distributors",
                                      currency=self.company.currency)
        PricelistItem.objects.create(pricelist=pl, value=10)  # 10% off everything
        PricelistItem.objects.create(pricelist=pl, category=self.cat, min_qty=100, value=15)
        PricelistItem.objects.create(pricelist=pl, product=self.vaccine, min_qty=500,
                                     kind=PricelistItem.FIXED, value=70)
        self.assertEqual(S.price_for(self.company, self.vaccine, 1, pl), 90)
        self.assertEqual(S.price_for(self.company, self.vaccine, 100, pl), 85)
        self.assertEqual(S.price_for(self.company, self.vaccine, 500, pl), 70)
        self.assertEqual(S.price_for(self.company, self.vaccine, 1), 100)

    def test_customer_terms_fill_the_quotation(self):
        pl = Pricelist.objects.create(company=self.company, name="Key accounts",
                                      currency=self.company.currency)
        PricelistItem.objects.create(pricelist=pl, value=20)
        CustomerTerms.objects.create(company=self.company, partner=self.customer, pricelist=pl)
        so = self.order(10)
        self.assertEqual(so.pricelist, pl)
        ln = so.lines.get()
        self.assertEqual(ln.price_unit, 80)
        self.assertEqual(so.amount_untaxed, 800)
        self.assertEqual(so.amount_tax, Decimal("112.00"))  # 14% VAT


class CheckTests(SalesTestCase):
    def blockers(self, so):
        return S.check_order(so)[0]

    def test_valid_order_passes(self):
        self.assertEqual(self.blockers(self.order()), [])

    def test_licence_must_be_valid(self):
        PartnerLicence.objects.update(expiry_date=TODAY() - timedelta(days=1))
        so = self.order()
        self.assertTrue(any("Vet trade licence" in b for b in self.blockers(so)))
        with self.assertRaises(ValidationError):
            S.confirm_order(self.rep, so)

    def test_product_must_be_registered_in_customers_market(self):
        from core.models import Country
        ly = Country.objects.create(code="LY", name="Libya", currency=self.company.currency)
        self.customer.country = ly
        self.customer.save()
        self.assertTrue(any("not registered" in b for b in self.blockers(self.order())))

    def test_cold_chain_capability(self):
        self.customer.cold_chain_capable = False
        self.customer.save()
        self.assertTrue(any("cold-chain" in b for b in self.blockers(self.order())))

    def test_shelf_life(self):
        short = self.stock(50, 40, "SHORT")
        so = self.order(5, lot=short)
        self.assertTrue(any("shelf life" in b for b in self.blockers(so)))
        # Without a lot, short-dated stock is not counted as available.
        CustomerTerms.objects.create(company=self.company, partner=self.customer,
                                     min_shelf_life_days=450)
        _, _, warnings = S.check_order(self.order(5))
        self.assertTrue(any("shelf life" in w for w in warnings))

    def test_credit_hold_blocks(self):
        CustomerTerms.objects.create(company=self.company, partner=self.customer, on_hold=True,
                                     hold_reason="Cheque bounced")
        self.assertTrue(any("credit hold" in b for b in self.blockers(self.order())))


class ApprovalTests(SalesTestCase):
    def test_credit_limit_needs_finance(self):
        CustomerTerms.objects.create(company=self.company, partner=self.customer,
                                     credit_limit=1000)
        so = self.order(10)  # 1,140 with VAT
        S.confirm_order(self.rep, so)
        self.assertEqual(so.state, SaleOrder.TO_APPROVE)
        self.assertFalse(Picking.objects.filter(kind=Picking.DELIVERY).exists())
        with self.assertRaises(ValidationError):
            S.approve_order(self.users["sales_manager"], so)  # credit is finance's call
        S.approve_order(self.users["finance"], so)
        self.assertEqual(so.state, SaleOrder.SALE)

    def test_discount_needs_sales_manager(self):
        BusinessRule.objects.create(company=self.company, key="sales_discount_approval_pct",
                                    value=10)
        so = self.order(10, discount=15)
        S.confirm_order(self.rep, so)
        self.assertEqual(so.state, SaleOrder.TO_APPROVE)
        with self.assertRaises(ValidationError):
            S.reject_order(self.users["sales_manager"], so, "")
        S.reject_order(self.users["sales_manager"], so, "Max 10%")
        self.assertEqual(so.state, SaleOrder.DRAFT)
        so.lines.update(discount=5)
        S.confirm_order(self.rep, so)
        self.assertEqual(so.state, SaleOrder.SALE)

    def test_lower_price_counts_as_discount(self):
        so = self.order(10, price_unit=80)
        self.assertEqual(S.check_order(so)[1][0]["code"], "discount")


class FlowTests(SalesTestCase):
    def test_order_delivery_invoice_payment(self):
        older = self.stock(30, 200, "OLDER")
        so = self.order(40)
        S.confirm_order(self.rep, so)
        self.deliver(so)
        ln = so.lines.get()
        ln.refresh_from_db()
        self.assertEqual(ln.qty_delivered, 40)
        lots = set(MoveLine.objects.filter(move__sale_line=ln).values_list("lot__name",
                                                                           flat=True))
        self.assertEqual(lots, {"OLDER", "GOOD"})  # earliest expiry first
        inv = S.create_invoice(self.users["finance"], so)
        il = inv.lines.get()
        self.assertIn("OLDER", il.lot_info)
        self.assertIn(f"exp. {older.expiry_date:%m/%Y}", il.lot_info)
        A.post_invoice(self.users["finance"], inv)
        self.assertEqual(self.acc("4100"), Decimal("-4000.00"))
        self.assertEqual(self.acc("5100"), Decimal("2000.00"))  # cost of sales at delivery
        so.refresh_from_db()
        self.assertEqual(so.state, SaleOrder.DONE)
        with self.assertRaises(ValidationError):
            S.create_invoice(self.users["finance"], so)

    def test_partial_delivery_invoices_what_shipped(self):
        so = self.order(250)  # only 200 in stock
        S.confirm_order(self.rep, so)
        self.deliver(so)
        inv = S.create_invoice(None, so)
        self.assertEqual(inv.lines.get().quantity, 200)
        self.assertEqual(so.delivery_status(), "partial")

    def test_return_creates_credit_note_and_goes_to_qa(self):
        so = self.order(20)
        S.confirm_order(self.rep, so)
        delivery = self.deliver(so)
        inv = S.create_invoice(None, so)
        A.post_invoice(None, inv)
        ml = MoveLine.objects.get(move__picking=delivery)
        ret = I.create_return(self.users["warehouse"], delivery, [(ml, 5)])
        I.validate_picking(self.users["warehouse"], ret)
        ln = so.lines.get()
        ln.refresh_from_db()
        self.assertEqual(ln.qty_delivered, 15)
        cn = Invoice.objects.get(kind=Invoice.OUT_REFUND)
        self.assertEqual(cn.state, Invoice.DRAFT)
        self.assertEqual(cn.reversed_of, inv)
        self.assertEqual(cn.lines.get().quantity, 5)
        A.post_invoice(None, cn)
        ln.refresh_from_db()
        self.assertEqual(ln.qty_invoiced, 15)
        # The returned goods wait in quarantine for QA.
        qc = QualityCheck.objects.get(picking=ret)
        self.assertEqual(qc.quantity, 5)

    def test_cancel_only_before_delivery(self):
        so = self.order(10)
        S.confirm_order(self.rep, so)
        S.cancel_order(self.rep, so)
        self.assertEqual(Picking.objects.get(kind=Picking.DELIVERY).state, Picking.CANCELLED)
        so2 = self.order(10)
        S.confirm_order(self.rep, so2)
        self.deliver(so2)
        with self.assertRaises(ValidationError):
            S.cancel_order(self.rep, so2)

    def test_specific_lot_is_delivered(self):
        near = self.stock(30, 120, "NEAR")
        so = self.order(10, lot=self.lot)
        S.confirm_order(self.rep, so)
        self.deliver(so)
        self.assertEqual(set(MoveLine.objects.filter(move__sale_line__order=so).values_list(
            "lot", flat=True)), {self.lot.pk})
        self.assertNotEqual(near, self.lot)


class CrmApiTests(SalesTestCase):
    def test_create_quotation_and_summary(self):
        so = S.create_quotation(company=self.company, customer=self.customer,
                                lines=[{"product": self.vaccine, "quantity": Decimal(10)}],
                                user=self.rep, origin="CRM opportunity OPP/2026/00012",
                                note="Follow-up visit")
        self.assertEqual(so.state, SaleOrder.DRAFT)
        self.assertEqual(so.origin, "CRM opportunity OPP/2026/00012")
        self.assertTrue(so.get_absolute_url().startswith("/sales/orders/"))
        S.confirm_order(self.rep, so)
        self.deliver(so)
        A.post_invoice(None, S.create_invoice(None, so))
        summary = S.customer_sales_summary(self.company, self.customer)
        self.assertEqual(summary["orders_12m"], 1)
        self.assertEqual(summary["revenue_12m"], Decimal("1000.00"))
        self.assertEqual(summary["last_order_date"], TODAY())
        self.assertEqual(summary["top_products"], [(self.vaccine, Decimal(10))])


class ScreenTests(SalesTestCase):
    def test_pages_render(self):
        pl = Pricelist.objects.create(company=self.company, name="PL",
                                      currency=self.company.currency)
        t = CustomerTerms.objects.create(company=self.company, partner=self.customer,
                                         credit_limit=100000)
        so = self.order()
        S.confirm_order(self.rep, so)
        self.assert_nav_pages_render(["sales"])
        for role in ("sales", "sales_manager", "finance"):
            c = self.client_for(role)
            for url in [so.get_absolute_url(), f"/sales/orders/{so.pk}/pdf/",
                        pl.get_absolute_url(), "/sales/analysis/?by=region"
                        if role != "sales" else "/sales/quotations/"]:
                with self.subTest(role=role, url=url):
                    self.assertEqual(c.get(url).status_code, 200)
        c = self.client_for("sales_manager")
        for url in ["/sales/orders/new/", "/sales/pricelists/new/", "/sales/terms/new/",
                    f"/sales/terms/{t.pk}/", "/sales/analysis/?export=xlsx"]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)

    def test_rep_sees_only_own_customers(self):
        other = Partner.objects.create(company=self.company, name="Other", is_customer=True,
                                       country=self.company.country, cold_chain_capable=True)
        so = S.create_order(self.company, other, [{"product": self.vaccine, "quantity": 1}],
                            user=self.users["sales_manager"], warehouse=self.wh,
                            salesperson=self.users["sales_manager"])
        self.assertEqual(self.client_for("sales").get(so.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client_for("sales_manager").get(
            so.get_absolute_url()).status_code, 200)

    def test_quotation_through_screens(self):
        c = self.client_for("sales")
        r = c.post("/sales/orders/new/", {
            "customer": self.customer.pk, "date_order": TODAY(), "warehouse": self.wh.pk,
            "salesperson": self.rep.pk, "client_order_ref": "PO-55", "origin": "", "note": "",
            "ln-TOTAL_FORMS": 1, "ln-INITIAL_FORMS": 0, "ln-MIN_NUM_FORMS": 0,
            "ln-MAX_NUM_FORMS": 1000, "ln-0-product": self.vaccine.pk, "ln-0-quantity": 3,
            "ln-0-price_unit": "", "ln-0-discount": 0})
        self.assertEqual(r.status_code, 302, r.content.decode()[-2000:])
        so = SaleOrder.objects.get()
        self.assertEqual(so.amount_untaxed, 300)
        c.post(so.get_absolute_url(), {"action": "confirm"})
        so.refresh_from_db()
        self.assertEqual(so.state, SaleOrder.SALE)
        self.deliver(so)
        r = self.client_for("finance").post(so.get_absolute_url(), {"action": "invoice"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Invoice.objects.get().lines.get().quantity, 3)
