from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from contacts.models import Partner
from core.models import Currency, ExchangeRate
from core.testing import FoundationTestCase
from products.models import Product, ProductCategory

from . import services as S
from .models import Account, Invoice, Journal, JournalEntry, JournalItem, Tax

TODAY = timezone.localdate


class AccountingTestCase(FoundationTestCase):
    def setUp(self):
        self.s = S.install_chart(self.company, "eg")
        self.customer = Partner.objects.create(company=self.company, name="Farm",
                                               is_customer=True)
        self.vendor = Partner.objects.create(company=self.company, name="Maker",
                                             is_vendor=True)
        self.cat = ProductCategory.objects.create(name="Pharma")
        self.drug = Product.objects.create(company=self.company, sku="D1", name="Drug",
                                           category=self.cat, uom=self.unit, list_price=100,
                                           standard_cost=60)
        self.bank = Journal.objects.get(company=self.company, code="BNK1")
        self.usd = Currency.objects.create(code="USD", name="US Dollar")
        ExchangeRate.objects.create(company=self.company, currency=self.usd,
                                    date=TODAY() - timedelta(days=10), rate=Decimal("48"))
        self.acc = lambda code: Account.objects.get(company=self.company, code=code)

    def balance(self, code):
        agg = JournalItem.objects.filter(account=self.acc(code), entry__state="posted"
                                         ).aggregate(d=Sum("debit"), c=Sum("credit"))
        return (agg["d"] or 0) - (agg["c"] or 0)

    def assert_all_balanced(self):
        for e in JournalEntry.objects.all():
            self.assertEqual(e.total_debit, e.total_credit, e)


class InvoiceTests(AccountingTestCase):
    def test_chart_installed(self):
        self.assertEqual(self.s.receivable_account.code, "1200")
        self.assertEqual(self.s.default_sale_tax.rate, 14)
        self.assertTrue(Journal.objects.filter(company=self.company, kind="sale").exists())

    def test_customer_invoice_with_vat(self):
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"product": self.drug, "quantity": 3, "price_unit": 100, "discount": 10}])
        self.assertEqual(inv.amount_untaxed, Decimal("270.00"))
        self.assertEqual(inv.amount_tax, Decimal("37.80"))
        self.assertEqual(inv.amount_total, Decimal("307.80"))
        S.post_invoice(self.users["accountant"], inv)
        self.assert_all_balanced()
        self.assertEqual(self.balance("1200"), Decimal("307.80"))
        self.assertEqual(self.balance("4100"), Decimal("-270.00"))
        self.assertEqual(self.balance("2200"), Decimal("-37.80"))
        self.assertTrue(inv.name.startswith("INV/"))

    def test_price_included_tax(self):
        t = Tax.objects.create(company=self.company, name="VAT incl", scope="sale", rate=14,
                               price_include=True, account=self.acc("2200"))
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": 114, "taxes": [t]}])
        self.assertEqual(inv.amount_untaxed, Decimal("100.00"))
        self.assertEqual(inv.amount_total, Decimal("114.00"))

    def test_payment_terms_split_due_dates(self):
        from .models import PaymentTerm
        term = PaymentTerm.objects.get(company=self.company, name__startswith="50%")
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": 1000, "taxes": []}],
            payment_term=term, invoice_date=TODAY())
        S.post_invoice(None, inv)
        items = inv.entry.items.filter(account__code="1200").order_by("date_maturity")
        self.assertEqual([i.debit for i in items], [Decimal("500.00"), Decimal("500.00")])
        self.assertEqual(items[1].date_maturity, TODAY() + timedelta(days=60))

    def test_payment_and_partial_payment(self):
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": 1000, "taxes": []}])
        S.post_invoice(None, inv)
        S.register_payment(None, [inv], self.bank, amount=400)
        inv.refresh_from_db()
        self.assertEqual(inv.payment_state, Invoice.PARTIAL)
        self.assertEqual(inv.amount_residual, Decimal("600.00"))
        S.register_payment(None, [inv], self.bank)
        inv.refresh_from_db()
        self.assertEqual(inv.payment_state, Invoice.PAID)
        self.assertEqual(S.partner_balance(self.company, self.customer), 0)
        self.assertEqual(self.balance("1100"), Decimal("1000.00"))

    def test_credit_note_reverses_invoice(self):
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"product": self.drug, "quantity": 2, "price_unit": 100}])
        S.post_invoice(None, inv)
        cn = S.create_credit_note(None, inv, [(inv.lines.get(), 1)], reason="Returned")
        S.post_invoice(None, cn)
        inv.refresh_from_db()
        self.assertEqual(inv.amount_residual, Decimal("114.00"))
        self.assertEqual(self.balance("1200"), Decimal("114.00"))
        self.assert_all_balanced()
        with self.assertRaises(ValidationError):
            S.create_credit_note(None, inv, [(inv.lines.get(), 3)])

    def test_vendor_bill_needs_reference_and_no_duplicates(self):
        bill = S.create_invoice(self.company, Invoice.IN_INVOICE, self.vendor, [
            {"description": "Freight", "quantity": 1, "price_unit": 500}])
        with self.assertRaises(ValidationError):
            S.post_invoice(None, bill)
        bill.ref = "V-1"
        bill.save()
        S.post_invoice(None, bill)
        self.assertEqual(self.balance("2100"), Decimal("-570.00"))
        self.assertEqual(self.balance("1400"), Decimal("70.00"))
        dup = S.create_invoice(self.company, Invoice.IN_INVOICE, self.vendor, [
            {"description": "Freight", "quantity": 1, "price_unit": 500}], ref="V-1")
        with self.assertRaises(ValidationError):
            S.post_invoice(None, dup)

    def test_bill_price_difference(self):
        bill = S.create_invoice(self.company, Invoice.IN_INVOICE, self.vendor, [
            {"product": self.drug, "quantity": 10, "price_unit": 65, "taxes": [],
             "expected_cost": Decimal("600")}], ref="V-2")
        S.post_invoice(None, bill)
        self.assertEqual(self.balance("2150"), Decimal("600.00"))
        self.assertEqual(self.balance("5110"), Decimal("50.00"))

    def test_lock_date(self):
        self.s.lock_date = TODAY()
        self.s.save()
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": 10}], invoice_date=TODAY())
        with self.assertRaises(ValidationError):
            S.post_invoice(None, inv)


class MultiCurrencyTests(AccountingTestCase):
    def test_exchange_difference_on_payment(self):
        bill = S.create_invoice(self.company, Invoice.IN_INVOICE, self.vendor, [
            {"description": "Vaccines", "quantity": 1, "price_unit": 1000, "taxes": []}],
            currency=self.usd, ref="US-1", invoice_date=TODAY() - timedelta(days=5))
        S.post_invoice(None, bill)
        self.assertEqual(self.balance("2100"), Decimal("-48000.00"))
        ExchangeRate.objects.create(company=self.company, currency=self.usd, date=TODAY(),
                                    rate=Decimal("50"))
        usd_bank = Journal.objects.create(company=self.company, code="USD", name="USD bank",
                                          kind="bank", currency=self.usd,
                                          default_account=self.acc("1100"))
        S.register_payment(None, [bill], usd_bank)
        bill.refresh_from_db()
        self.assertEqual(bill.payment_state, Invoice.PAID)
        self.assertEqual(self.balance("2100"), 0)
        self.assertEqual(self.balance("7200"), Decimal("2000.00"))  # paid 50,000 for 48,000
        self.assertEqual(self.balance("1100"), Decimal("-50000.00"))
        self.assert_all_balanced()

    def test_missing_rate_is_reported(self):
        eur = Currency.objects.create(code="EUR", name="Euro")
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": 10}], currency=eur)
        with self.assertRaises(ValidationError):
            S.post_invoice(None, inv)


class ManualEntryTests(AccountingTestCase):
    def test_unbalanced_entry_is_refused(self):
        misc = self.s.general_journal
        with self.assertRaises(ValidationError):
            S.create_entry(self.company, misc, TODAY(), [
                {"account": self.acc("6500"), "debit": 100},
                {"account": self.acc("1100"), "credit": 90}])

    def test_reverse_entry(self):
        e = S.create_entry(self.company, self.s.general_journal, TODAY(), [
            {"account": self.acc("6500"), "debit": 100},
            {"account": self.acc("1100"), "credit": 100}])
        S.reverse_entry(None, e)
        self.assertEqual(self.balance("6500"), 0)


class StockEntryTests(AccountingTestCase):
    def test_stock_moves_post_entries(self):
        from inventory import services as I
        from inventory.models import Picking

        wh = I.create_warehouse(self.company, "Main", "MN")
        p = I.create_picking(self.company, Picking.RECEIPT, wh,
                             [{"product": self.drug, "quantity": 10, "price_unit": 60}])
        I.set_receipt_lots(p.moves.get(), [{"lot_name": "L1", "quantity": 10,
                                            "expiry_date": TODAY() + timedelta(days=700)}])
        I.validate_picking(None, p)
        self.assertEqual(self.balance("1300"), Decimal("600.00"))
        self.assertEqual(self.balance("2150"), Decimal("-600.00"))
        for qc in p.quality_checks.all():
            I.inspect(self.users["qa"], qc, approved=10, rejected=0)
        self.assertEqual(self.balance("1300"), Decimal("600.00"))  # release is internal
        d = I.create_picking(self.company, Picking.DELIVERY, wh,
                             [{"product": self.drug, "quantity": 4}], partner=self.customer)
        I.validate_picking(None, d)
        self.assertEqual(self.balance("1300"), Decimal("360.00"))
        self.assertEqual(self.balance("5100"), Decimal("240.00"))
        self.assert_all_balanced()


class ScreenTests(AccountingTestCase):
    def test_pages_render(self):
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": 10}])
        S.post_invoice(None, inv)
        self.assert_nav_pages_render(["accounting"])
        c = self.client_for("accountant")
        for url in [inv.get_absolute_url(), f"/accounting/invoices/{inv.pk}/pdf/",
                    inv.entry.get_absolute_url(), self.acc("1200").get_absolute_url(),
                    "/accounting/invoices/new/out_invoice/", "/accounting/entries/new/",
                    "/accounting/payments/new/"]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)

    def test_invoice_through_screens(self):
        c = self.client_for("accountant")
        r = c.post("/accounting/invoices/new/out_invoice/", {
            "partner": self.customer.pk, "currency": self.company.currency.pk,
            "invoice_date": TODAY(), "ref": "", "origin": "", "narration": "",
            "ln-TOTAL_FORMS": 1, "ln-INITIAL_FORMS": 0, "ln-MIN_NUM_FORMS": 0,
            "ln-MAX_NUM_FORMS": 1000, "ln-0-product": self.drug.pk, "ln-0-quantity": 2,
            "ln-0-price_unit": 100, "ln-0-discount": 0,
            "ln-0-taxes": [self.s.default_sale_tax.pk]})
        self.assertEqual(r.status_code, 302, r.content.decode()[-3000:])
        inv = Invoice.objects.get()
        self.assertEqual(inv.amount_total, Decimal("228.00"))
        c.post(inv.get_absolute_url(), {"action": "post"})
        inv.refresh_from_db()
        self.assertEqual(inv.state, Invoice.POSTED)
        c.post(inv.get_absolute_url(), {"action": "pay", "journal": self.bank.pk,
                                        "amount": "228.00", "date": TODAY(),
                                        "method": "transfer", "ref": "TR1"})
        inv.refresh_from_db()
        self.assertEqual(inv.payment_state, Invoice.PAID)

    def test_setup_screen_installs_chart(self):
        from core.testing import make_company, make_user
        other = make_company("Other Co")
        u = make_user(other, "finance", email="f@other.test")
        from django.test import Client
        c = Client()
        c.force_login(u)
        self.assertEqual(c.get("/accounting/invoices/").status_code, 200)
        r = c.post("/accounting/settings/", {"template": "generic"})
        self.assertEqual(r.status_code, 302)
        self.assertIsNotNone(S.settings_for(other))
