from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounting import services as A
from accounting.models import Account, Invoice, JournalItem
from contacts.models import Partner
from core.models import BusinessRule, Country, Currency, ExchangeRate
from core.testing import FoundationTestCase
from inventory import services as I
from inventory.models import Picking, QualityCheck
from products.models import Product, ProductCategory, ProductRegistration

from . import services as S
from .models import PurchaseOrder, VendorPrice

TODAY = timezone.localdate


class PurchaseTestCase(FoundationTestCase):
    def setUp(self):
        A.install_chart(self.company, "eg")
        self.buyer = self.users["procurement"]
        self.wh = I.create_warehouse(self.company, "Main", "MN")
        self.cat = ProductCategory.objects.create(name="Vaccines", is_regulated=True)
        self.vaccine = Product.objects.create(
            company=self.company, sku="V1", name="Vaccine", category=self.cat, uom=self.unit,
            storage="refrigerated", shelf_life_days=540, standard_cost=50)
        ProductRegistration.objects.create(product=self.vaccine, country=self.company.country,
                                           registration_no="R1",
                                           expiry_date=TODAY() + timedelta(days=500))
        self.usd = Currency.objects.create(code="USD", name="US Dollar")
        ExchangeRate.objects.create(company=self.company, currency=self.usd,
                                    date=TODAY() - timedelta(days=30), rate=Decimal("50"))
        de = Country.objects.create(code="DE", name="Germany", currency=self.usd)
        self.vendor = Partner.objects.create(company=self.company, name="Euro Vax",
                                             is_vendor=True, country=de)
        self.local = Partner.objects.create(company=self.company, name="Local",
                                            is_vendor=True, country=self.company.country)
        self.vp = VendorPrice.objects.create(company=self.company, vendor=self.vendor,
                                             product=self.vaccine, price=2, currency=self.usd,
                                             min_qty=100, order_multiple=50, lead_time_days=45)

    def acc(self, code):
        from django.db.models import Sum
        agg = JournalItem.objects.filter(account__company=self.company, account__code=code,
                                         entry__state="posted").aggregate(d=Sum("debit"),
                                                                          c=Sum("credit"))
        return (agg["d"] or 0) - (agg["c"] or 0)

    def rfq(self, qty=200, **kw):
        kw.setdefault("import_permit_no", "IP-1")
        kw.setdefault("incoterm", "CIP")
        return S.create_rfq(self.company, self.vendor, [{"product": self.vaccine,
                                                         "quantity": qty}],
                            user=self.buyer, warehouse=self.wh, **kw)

    def receive_all(self, po, qty=None):
        p = Picking.objects.get(moves__purchase_line__order=po, state=Picking.READY)
        move = p.moves.get()
        I.set_receipt_lots(move, [{"lot_name": "LOT1", "quantity": qty or move.quantity,
                                   "expiry_date": TODAY() + timedelta(days=500)}])
        I.validate_picking(self.users["warehouse"], p)
        return p


class VendorPriceTests(PurchaseTestCase):
    def test_moq_and_multiple_rounding(self):
        self.assertEqual(S.round_to_moq(30, self.vp), 100)
        self.assertEqual(S.round_to_moq(120, self.vp), 150)
        self.assertEqual(S.round_to_moq(0, self.vp), 0)

    def test_price_list_fills_rfq(self):
        po = self.rfq()
        ln = po.lines.get()
        self.assertEqual(po.currency, self.usd)
        self.assertEqual(ln.price_unit, 2)
        self.assertEqual(ln.date_planned, TODAY() + timedelta(days=45))
        self.assertEqual(ln.taxes.count(), 0)  # imports: VAT is paid at customs
        self.assertEqual(po.amount_total, 400)
        self.assertEqual(po.amount_total_company, 20000)

    def test_below_moq_is_warned(self):
        po = self.rfq(qty=40)
        self.assertTrue(any("minimum order" in w for w in S.order_warnings(po)))


class OrderFlowTests(PurchaseTestCase):
    def test_import_needs_permit(self):
        po = self.rfq(import_permit_no="")
        with self.assertRaises(ValidationError):
            S.confirm_order(self.buyer, po)

    def test_unregistered_product_cannot_be_ordered(self):
        ProductRegistration.objects.all().delete()
        with self.assertRaises(ValidationError):
            S.confirm_order(self.buyer, self.rfq())

    def test_approval_threshold(self):
        BusinessRule.objects.create(company=self.company, key="po_approval_value", value=10000)
        po = self.rfq()
        S.confirm_order(self.buyer, po)
        self.assertEqual(po.state, PurchaseOrder.TO_APPROVE)
        self.assertFalse(Picking.objects.exists())
        with self.assertRaises(ValidationError):
            S.approve_order(self.users["sales"], po)
        S.approve_order(self.users["gm"], po)
        self.assertEqual(po.state, PurchaseOrder.PURCHASE)
        self.assertEqual(Picking.objects.get().kind, Picking.RECEIPT)

    def test_full_flow_receipt_bill_payment(self):
        po = self.rfq()
        S.confirm_order(self.buyer, po)
        receipt = self.receive_all(po, qty=150)
        po.refresh_from_db()
        line = po.lines.get()
        self.assertEqual(line.qty_received, 150)
        self.assertEqual(po.receipt_status(), "partial")
        self.assertEqual(Picking.objects.filter(backorder_of=receipt).count(), 1)
        # Stock valued at 2 USD × 50 = 100 EGP each.
        self.assertEqual(self.acc("1300"), Decimal("15000.00"))
        self.assertEqual(self.acc("2150"), Decimal("-15000.00"))
        # The bill arrives at a different rate: the difference goes to price difference.
        ExchangeRate.objects.create(company=self.company, currency=self.usd, date=TODAY(),
                                    rate=Decimal("52"))
        bill = S.create_bill(self.users["accountant"], po, ref="EV-77")
        self.assertEqual(bill.lines.get().quantity, 150)
        line.refresh_from_db()
        self.assertEqual(line.qty_billed, 150)
        A.post_invoice(self.users["accountant"], bill)
        self.assertEqual(self.acc("2150"), 0)
        self.assertEqual(self.acc("5110"), Decimal("600.00"))  # 150 × 2 × (52 − 50)
        self.assertEqual(self.acc("2100"), Decimal("-15600.00"))
        with self.assertRaises(ValidationError):  # nothing more received to bill
            S.create_bill(self.users["accountant"], po)

    def test_qa_return_to_vendor_reduces_received(self):
        from core.models import ReasonCode
        po = self.rfq(qty=100)
        S.confirm_order(self.buyer, po)
        self.receive_all(po)
        qc = QualityCheck.objects.get()
        reason = ReasonCode.objects.create(kind="qa-reject", code="temp", label="Warm")
        I.inspect(self.users["qa"], qc, approved=80, rejected=20, reason=reason,
                  disposition=QualityCheck.RETURN_VENDOR)
        ret = Picking.objects.get(kind=Picking.RETURN_OUT)
        ret.cold_chain_checked = True
        ret.save()
        I.validate_picking(self.users["warehouse"], ret)
        line = po.lines.get()
        line.refresh_from_db()
        self.assertEqual(line.qty_received, 80)

    def test_cancel_only_before_receipt(self):
        po = self.rfq()
        S.confirm_order(self.buyer, po)
        S.cancel_order(self.buyer, po)
        self.assertEqual(Picking.objects.get().state, Picking.CANCELLED)
        po2 = self.rfq()
        S.confirm_order(self.buyer, po2)
        self.receive_all(po2)
        with self.assertRaises(ValidationError):
            S.cancel_order(self.buyer, po2)

    def test_open_po_quantity(self):
        po = self.rfq(qty=300)
        S.confirm_order(self.buyer, po)
        self.assertEqual(S.open_po_qty(self.company, self.vaccine), 300)
        self.receive_all(po, qty=100)
        self.assertEqual(S.open_po_qty(self.company, self.vaccine), 200)

    def test_vendor_credit_note_reduces_billed(self):
        po = self.rfq(qty=100)
        S.confirm_order(self.buyer, po)
        self.receive_all(po)
        bill = S.create_bill(None, po, ref="B1")
        A.post_invoice(None, bill)
        cn = A.create_credit_note(None, bill, [(bill.lines.get(), 10)])
        A.post_invoice(None, cn)
        self.assertEqual(po.lines.get().qty_billed, 90)


class ScreenTests(PurchaseTestCase):
    def test_pages_render(self):
        po = self.rfq()
        S.confirm_order(self.buyer, po)
        self.receive_all(po)
        self.assert_nav_pages_render(["purchase"])
        c = self.client_for("procurement")
        for url in [po.get_absolute_url(), f"/purchase/orders/{po.pk}/pdf/",
                    "/purchase/orders/new/", "/purchase/analysis/?by=product",
                    "/purchase/analysis/?export=xlsx", "/purchase/prices/new/",
                    f"/purchase/prices/{self.vp.pk}/"]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)

    def test_rfq_through_screens(self):
        c = self.client_for("procurement")
        r = c.post("/purchase/orders/new/", {
            "vendor": self.local.pk, "date_order": TODAY(), "warehouse": self.wh.pk,
            "currency": self.company.currency.pk, "vendor_ref": "", "origin": "",
            "incoterm": "", "incoterm_place": "", "shipping_mode": "", "port_of_entry": "",
            "import_permit_no": "", "notes": "",
            "ln-TOTAL_FORMS": 1, "ln-INITIAL_FORMS": 0, "ln-MIN_NUM_FORMS": 0,
            "ln-MAX_NUM_FORMS": 1000, "ln-0-product": self.vaccine.pk, "ln-0-quantity": 10,
            "ln-0-price_unit": "80", "ln-0-discount": 0})
        self.assertEqual(r.status_code, 302, r.content.decode()[-2000:])
        po = PurchaseOrder.objects.get()
        self.assertEqual(po.amount_untaxed, 800)
        self.assertEqual(po.amount_tax, Decimal("112.00"))  # local purchase: 14% VAT
        c.post(po.get_absolute_url(), {"action": "confirm"})
        po.refresh_from_db()
        self.assertEqual(po.state, PurchaseOrder.PURCHASE)
