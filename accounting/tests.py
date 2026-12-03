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


class ReportTests(AccountingTestCase):
    def setUp(self):
        super().setUp()
        from datetime import date
        self.year = date(TODAY().year, 1, 1)
        # Capital paid in, a sale, a bill and a bank charge.
        S.create_entry(self.company, self.bank, self.year, [
            {"account": self.acc("1100"), "balance": 10000},
            {"account": self.acc("3100"), "balance": -10000}], user=None)
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "Service", "quantity": 1, "price_unit": 1000}],
            invoice_date=TODAY() - timedelta(days=45), payment_term=None)
        S.post_invoice(None, inv)
        exp = S.create_invoice(self.company, Invoice.IN_INVOICE, self.vendor, [
            {"description": "Rent", "quantity": 1, "price_unit": 400,
             "account": self.acc("6200"), "taxes": []}], ref="R-1",
            invoice_date=TODAY() - timedelta(days=5))
        S.post_invoice(None, exp)
        self.inv, self.exp = inv, exp

    def test_trial_balance_balances(self):
        from . import reports as RP
        rows, tot = RP.trial_balance(self.company, self.year, TODAY())
        self.assertEqual(tot["debit"], tot["credit"])
        self.assertEqual(tot["closing"], 0)

    def test_profit_and_loss_and_balance_sheet(self):
        from . import reports as RP
        pl = RP.profit_and_loss(self.company, self.year, TODAY())
        self.assertEqual(pl["gross"], 1000)
        self.assertEqual(pl["net"], 600)
        bs = RP.balance_sheet(self.company, TODAY())
        self.assertEqual(bs["difference"], 0)
        self.assertEqual(bs["assets"], Decimal("11140.00"))  # bank + receivable with VAT

    def test_previous_years_go_to_retained_earnings(self):
        from datetime import date
        from . import reports as RP
        last = date(TODAY().year - 1, 6, 30)
        S.create_entry(self.company, self.bank, last, [
            {"account": self.acc("1100"), "balance": 500},
            {"account": self.acc("4100"), "balance": -500}])
        bs = RP.balance_sheet(self.company, TODAY())
        eq = bs["sections"][2]["groups"][-1]["lines"]
        self.assertEqual(eq[0][1], 500)  # retained earnings
        self.assertEqual(eq[1][1], 600)  # this year
        self.assertEqual(bs["difference"], 0)
        # This year's P&L does not include last year's sale.
        rows, _ = RP.trial_balance(self.company, self.year, TODAY())
        sales = next(r for r in rows if r["account"].code == "4100")
        self.assertEqual(sales["opening"], 0)

    def test_aged_receivables(self):
        from . import reports as RP
        ag = RP.aged_balances(self.company, "receivable")
        row = ag["rows"][0]
        self.assertEqual(row[0], self.customer)
        self.assertEqual(row[1][2], Decimal("1140.00"))  # 31–60 days past due
        payables = RP.aged_balances(self.company, "payable")
        self.assertEqual(payables["total"], Decimal("400.00"))

    def test_tax_report(self):
        from . import reports as RP
        tr = RP.tax_report(self.company, self.year, TODAY())
        self.assertEqual(tr["output"], Decimal("140.00"))
        self.assertEqual(tr["rows"][-1]["base"] if tr["rows"][-1]["tax"].scope == "sale"
                         else tr["rows"][0]["base"], Decimal("1000.00"))

    def test_report_screens(self):
        c = self.client_for("accountant")
        for url in ["/accounting/reports/", "/accounting/reports/trial-balance/",
                    "/accounting/reports/ledger/", f"/accounting/reports/ledger/?account="
                    f"{self.acc('1200').pk}&from=2000-01-01",
                    f"/accounting/reports/ledger/?partner={self.customer.pk}&from=2000-01-01",
                    "/accounting/reports/profit-loss/", "/accounting/reports/balance-sheet/",
                    "/accounting/reports/aged/?kind=payable", "/accounting/reports/tax/",
                    "/accounting/reports/trial-balance/?export=xlsx",
                    "/accounting/reports/profit-loss/?export=pdf",
                    "/accounting/reports/balance-sheet/?export=xlsx"]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)


class BankStatementTests(AccountingTestCase):
    def upload(self, text):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile("statement.csv", text.encode())

    def invoice(self, amount):
        inv = S.create_invoice(self.company, Invoice.OUT_INVOICE, self.customer, [
            {"description": "x", "quantity": 1, "price_unit": amount, "taxes": []}])
        return S.post_invoice(None, inv) or inv

    def test_import_suggest_and_match(self):
        from . import bank as B
        inv = self.invoice(500)
        paid = self.invoice(300)
        pay = S.register_payment(None, [paid], self.bank, date=TODAY())
        st = B.import_statement(self.company, None, self.bank, self.upload(
            f"Date,Description,Reference,Debit,Credit\n"
            f"{TODAY()},Transfer from Farm,{inv.name},,500.00\n"
            f"{TODAY()},Farm payment,,,300.00\n"
            f"{TODAY()},Monthly fee,,25.00,\n"), balance_start=0, balance_end=775)
        self.assertEqual(B.statement_difference(st), 0)
        l1, l2, l3 = st.lines.order_by("id")
        items, invs = B.suggestions(l1)
        self.assertEqual(invs, [inv])
        B.match_invoices(None, l1, invs)
        inv.refresh_from_db()
        self.assertEqual(inv.payment_state, Invoice.PAID)
        items, _ = B.suggestions(l2)
        self.assertEqual([i.entry for i in items], [pay.entry])
        B.match_items(None, l2, items)
        B.write_off(None, l3, self.acc("6600"), "Bank fee")
        self.assertEqual(self.balance("6600"), 25)
        self.assertFalse(st.lines.filter(is_reconciled=False).exists())
        self.assertFalse(B.outstanding_items(self.bank).exists())
        # Importing the same file again adds nothing.
        with self.assertRaises(ValidationError):
            B.import_statement(self.company, None, self.bank, self.upload(
                f"Date,Description,Reference,Debit,Credit\n"
                f"{TODAY()},Monthly fee,,25.00,\n"))
        # Undoing the bank fee reverses it.
        B.unmatch(None, l3)
        self.assertEqual(self.balance("6600"), 0)
        self.assertFalse(B.outstanding_items(self.bank).exists())

    def test_match_amount_must_agree(self):
        from . import bank as B
        paid = self.invoice(300)
        S.register_payment(None, [paid], self.bank, date=TODAY())
        st = B.import_statement(self.company, None, self.bank, self.upload(
            f"Date,Description,Amount\n{TODAY()},Partial,250\n"))
        with self.assertRaises(ValidationError):
            B.match_items(None, st.lines.get(), B.outstanding_items(self.bank))

    def test_statement_screens(self):
        from . import bank as B
        self.invoice(500)
        st = B.import_statement(self.company, None, self.bank, self.upload(
            f"Date,Description,Amount\n{TODAY()},Transfer from Farm,500\n"))
        c = self.client_for("accountant")
        for url in ["/accounting/statements/", "/accounting/statements/import/",
                    st.get_absolute_url()]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)
        line = st.lines.get()
        inv = Invoice.objects.get(kind=Invoice.OUT_INVOICE)
        c.post(st.get_absolute_url(), {"line": line.pk, "action": "invoices",
                                       "invoice": inv.pk})
        line.refresh_from_db()
        self.assertTrue(line.is_reconciled)
