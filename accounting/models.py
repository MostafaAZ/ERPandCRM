"""Accounting: chart of accounts, journals, taxes, payment terms, journal
entries, customer invoices and vendor bills (with credit notes), payments,
reconciliation and bank statements.

Every posted document creates a balanced ``JournalEntry``. Amounts on journal
items are in the company currency (``debit`` / ``credit``) and, for foreign
currency documents, also in the document currency (``amount_currency``).
Business logic lives in ``accounting.services``.
"""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.models import Company, CompanyOwned, Currency

User = settings.AUTH_USER_MODEL
ZERO = Decimal(0)
AMOUNT = dict(max_digits=18, decimal_places=2, default=0)
RATE = dict(max_digits=18, decimal_places=8, default=1)


class Account(CompanyOwned):
    RECEIVABLE, PAYABLE, BANK, CASH = "receivable", "payable", "bank", "cash"
    CURRENT_ASSET, PREPAYMENT, FIXED_ASSET = "current_asset", "prepayment", "fixed_asset"
    CURRENT_LIABILITY, LONG_LIABILITY = "current_liability", "long_liability"
    EQUITY, EARNINGS = "equity", "earnings"
    INCOME, OTHER_INCOME = "income", "other_income"
    COST_OF_SALES, EXPENSE, DEPRECIATION = "cost_of_sales", "expense", "depreciation"
    TYPES = [(RECEIVABLE, "Receivable"), (BANK, "Bank"), (CASH, "Cash"),
             (CURRENT_ASSET, "Current assets"), (PREPAYMENT, "Prepayments"),
             (FIXED_ASSET, "Fixed assets"), (PAYABLE, "Payable"),
             (CURRENT_LIABILITY, "Current liabilities"),
             (LONG_LIABILITY, "Non-current liabilities"), (EQUITY, "Equity"),
             (EARNINGS, "Current year earnings"), (INCOME, "Revenue"),
             (OTHER_INCOME, "Other income"), (COST_OF_SALES, "Cost of sales"),
             (EXPENSE, "Expenses"), (DEPRECIATION, "Depreciation")]
    GROUPS = {RECEIVABLE: "asset", BANK: "asset", CASH: "asset", CURRENT_ASSET: "asset",
              PREPAYMENT: "asset", FIXED_ASSET: "asset", PAYABLE: "liability",
              CURRENT_LIABILITY: "liability", LONG_LIABILITY: "liability",
              EQUITY: "equity", EARNINGS: "equity", INCOME: "income",
              OTHER_INCOME: "income", COST_OF_SALES: "expense", EXPENSE: "expense",
              DEPRECIATION: "expense"}

    code = models.CharField(max_length=20)
    name = models.CharField(max_length=160)
    name_ar = models.CharField("Arabic name", max_length=160, blank=True)
    account_type = models.CharField(max_length=20, choices=TYPES)
    reconcile = models.BooleanField(
        default=False, help_text="Items on this account are matched (invoices with payments).")
    currency = models.ForeignKey(Currency, null=True, blank=True, on_delete=models.PROTECT,
                                 help_text="Only for accounts kept in one foreign currency")
    is_active = models.BooleanField(default=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["code"]
        unique_together = [("company", "code")]

    def __str__(self):
        return f"{self.code} {self.name}"

    @property
    def group(self):
        return self.GROUPS[self.account_type]

    @property
    def is_balance_sheet(self):
        return self.group in ("asset", "liability", "equity")

    def get_absolute_url(self):
        return reverse("accounting:account", args=[self.pk])


class Journal(CompanyOwned):
    SALE, PURCHASE, BANK, CASH, GENERAL = "sale", "purchase", "bank", "cash", "general"
    KINDS = [(SALE, "Sales"), (PURCHASE, "Purchases"), (BANK, "Bank"), (CASH, "Cash"),
             (GENERAL, "Miscellaneous")]

    code = models.CharField(max_length=8)
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=10, choices=KINDS)
    default_account = models.ForeignKey(Account, null=True, blank=True,
                                        on_delete=models.PROTECT, related_name="+",
                                        help_text="Bank or cash account for payment journals")
    currency = models.ForeignKey(Currency, null=True, blank=True, on_delete=models.PROTECT,
                                 help_text="Leave empty for the company currency")
    bank_account_number = models.CharField(max_length=60, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["kind", "code"]
        unique_together = [("company", "code")]

    def __str__(self):
        return self.name


class Tax(CompanyOwned):
    SALE, PURCHASE = "sale", "purchase"
    SCOPES = [(SALE, "Sales"), (PURCHASE, "Purchases")]

    name = models.CharField(max_length=60)
    scope = models.CharField(max_length=10, choices=SCOPES)
    rate = models.DecimalField("Rate (%)", max_digits=7, decimal_places=4, default=0)
    price_include = models.BooleanField("Included in price", default=False)
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="+",
                                help_text="Where the tax is posted. Empty: no tax line "
                                          "(exempt or zero-rated).")
    tax_group = models.CharField(max_length=40, default="VAT",
                                 help_text="Shown as a subtotal on documents, e.g. VAT")
    authority_code = models.CharField(
        max_length=20, blank=True, help_text="Tax type code for the tax authority's "
                                              "e-invoicing system, when used")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["scope", "name"]
        verbose_name_plural = "taxes"

    def __str__(self):
        return self.name

    def split(self, amount):
        """``(base, tax)`` for a line amount, honouring ``price_include``."""
        r = self.rate / 100
        if self.price_include:
            base = amount / (1 + r)
            return base, amount - base
        return amount, amount * r


class PaymentTerm(CompanyOwned):
    name = models.CharField(max_length=80)
    note = models.CharField(max_length=255, blank=True,
                            help_text="Printed on invoices, e.g. '50% now, rest in 30 days'")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def schedule(self, total, start):
        """``[(due_date, amount)]``: each line takes its percent; the last line
        takes what is left so the parts add up."""
        lines = list(self.lines.all()) or [PaymentTermLine(percent=100, days=0)]
        out, left = [], Decimal(total)
        for i, ln in enumerate(lines):
            part = left if i == len(lines) - 1 else (Decimal(total) * ln.percent / 100
                                                     ).quantize(Decimal("0.01"))
            left -= part
            out.append((start + timedelta(days=ln.days), part))
        return out


class PaymentTermLine(models.Model):
    term = models.ForeignKey(PaymentTerm, on_delete=models.CASCADE, related_name="lines")
    percent = models.DecimalField(max_digits=6, decimal_places=2, default=100)
    days = models.PositiveIntegerField(default=0, help_text="Days after the invoice date")

    class Meta:
        ordering = ["days", "id"]


class AccountingSettings(models.Model):
    """Per-company accounting setup: default accounts and journals (filled by
    a chart-of-accounts template) and the lock dates."""

    company = models.OneToOneField(Company, on_delete=models.CASCADE,
                                   related_name="accounting")
    chart_template = models.CharField(max_length=20, blank=True)
    lock_date = models.DateField(
        null=True, blank=True, help_text="No entry can be posted or changed on or before "
                                         "this date.")
    tax_lock_date = models.DateField(
        null=True, blank=True, help_text="No entry with taxes on or before this date "
                                         "(after the VAT return is filed).")
    fiscal_year_end_month = models.PositiveSmallIntegerField(default=12)

    def _acc(name, help_text=""):  # noqa: N805
        return models.ForeignKey(Account, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="+", help_text=help_text)

    receivable_account = _acc("receivable")
    payable_account = _acc("payable")
    income_account = _acc("income", "Default revenue account")
    expense_account = _acc("expense", "Default expense account")
    stock_account = _acc("stock", "Stock valuation")
    stock_input_account = _acc("stock input", "Goods received not billed")
    cogs_account = _acc("cogs", "Cost of goods sold")
    price_difference_account = _acc("price difference",
                                    "Difference between bill price and receipt cost")
    inventory_loss_account = _acc("inventory loss", "Count adjustments")
    scrap_account = _acc("scrap", "Write-offs of expired or damaged stock")
    landed_cost_account = _acc("landed cost", "Landed costs to allocate (cleared by the "
                                              "freight, customs and insurance bills)")
    exchange_gain_account = _acc("fx gain")
    exchange_loss_account = _acc("fx loss")
    bank_suspense_account = _acc("bank suspense", "Imported bank lines not yet matched")
    earnings_account = _acc("earnings", "Retained earnings")
    discount_account = _acc("discount", "Cash discounts and small payment differences")
    sale_journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="+")
    purchase_journal = models.ForeignKey(Journal, null=True, blank=True,
                                         on_delete=models.PROTECT, related_name="+")
    stock_journal = models.ForeignKey(Journal, null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="+")
    general_journal = models.ForeignKey(Journal, null=True, blank=True,
                                        on_delete=models.PROTECT, related_name="+")
    default_sale_tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name="+")
    default_purchase_tax = models.ForeignKey(Tax, null=True, blank=True,
                                             on_delete=models.SET_NULL, related_name="+")
    del _acc

    def __str__(self):
        return f"Accounting settings of {self.company}"


class JournalEntry(CompanyOwned):
    DRAFT, POSTED, CANCELLED = "draft", "posted", "cancelled"
    STATES = [(DRAFT, "Draft"), (POSTED, "Posted"), (CANCELLED, "Cancelled")]
    MANUAL, INVOICE, PAYMENT, STOCK, EXCHANGE, STATEMENT, OPENING, CLOSING = (
        "manual", "invoice", "payment", "stock", "exchange", "statement", "opening", "closing")
    KINDS = [(MANUAL, "Manual"), (INVOICE, "Invoice or bill"), (PAYMENT, "Payment"),
             (STOCK, "Stock valuation"), (EXCHANGE, "Exchange difference"),
             (STATEMENT, "Bank statement"), (OPENING, "Opening balance"),
             (CLOSING, "Year-end closing")]

    name = models.CharField(max_length=40, blank=True, db_index=True)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name="entries")
    date = models.DateField(default=timezone.localdate, db_index=True)
    ref = models.CharField("Reference", max_length=120, blank=True)
    kind = models.CharField(max_length=10, choices=KINDS, default=MANUAL)
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    narration = models.TextField(blank=True)
    reversed_entry = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="reversals")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    posted_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")
    posted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name_plural = "journal entries"

    def __str__(self):
        return self.name or f"Draft entry {self.pk}"

    def get_absolute_url(self):
        return reverse("accounting:entry", args=[self.pk])

    @property
    def total_debit(self):
        return sum((i.debit for i in self.items.all()), ZERO)

    @property
    def total_credit(self):
        return sum((i.credit for i in self.items.all()), ZERO)


class JournalItem(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name="items")
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="items")
    partner = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                on_delete=models.PROTECT, related_name="+")
    label = models.CharField(max_length=255, blank=True)
    debit = models.DecimalField(**AMOUNT)
    credit = models.DecimalField(**AMOUNT)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    amount_currency = models.DecimalField(
        max_digits=18, decimal_places=2, default=0,
        help_text="Signed amount in the item currency (debit positive)")
    date = models.DateField(db_index=True)
    date_maturity = models.DateField(null=True, blank=True)
    product = models.ForeignKey("products.Product", null=True, blank=True,
                                on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    tax = models.ForeignKey(Tax, null=True, blank=True, on_delete=models.PROTECT,
                            related_name="+", help_text="Set on tax lines")
    tax_base = models.DecimalField(max_digits=18, decimal_places=2, null=True, blank=True)
    taxes = models.ManyToManyField(Tax, blank=True, related_name="+",
                                   help_text="Taxes applied on this base line")
    amount_residual = models.DecimalField(**AMOUNT)
    amount_residual_currency = models.DecimalField(**AMOUNT)
    reconciled = models.BooleanField(default=False)
    statement_line = models.ForeignKey("BankStatementLine", null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["date", "entry_id", "id"]
        indexes = [models.Index(fields=["company", "account", "date"])]

    def __str__(self):
        return f"{self.entry} {self.account.code} {self.balance}"

    @property
    def balance(self):
        return self.debit - self.credit


class Reconciliation(models.Model):
    """A match of part of a debit item with part of a credit item."""

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    debit_item = models.ForeignKey(JournalItem, on_delete=models.CASCADE,
                                   related_name="matched_credits")
    credit_item = models.ForeignKey(JournalItem, on_delete=models.CASCADE,
                                    related_name="matched_debits")
    amount = models.DecimalField(**AMOUNT)
    amount_currency = models.DecimalField(**AMOUNT)
    date = models.DateField(default=timezone.localdate)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")


class Invoice(CompanyOwned):
    OUT_INVOICE, OUT_REFUND, IN_INVOICE, IN_REFUND = (
        "out_invoice", "out_refund", "in_invoice", "in_refund")
    KINDS = [(OUT_INVOICE, "Customer invoice"), (OUT_REFUND, "Customer credit note"),
             (IN_INVOICE, "Vendor bill"), (IN_REFUND, "Vendor credit note")]
    DRAFT, POSTED, CANCELLED = "draft", "posted", "cancelled"
    STATES = [(DRAFT, "Draft"), (POSTED, "Posted"), (CANCELLED, "Cancelled")]
    NOT_PAID, PARTIAL, PAID, REVERSED = "not_paid", "partial", "paid", "reversed"
    PAYMENT_STATES = [(NOT_PAID, "Not paid"), (PARTIAL, "Partially paid"), (PAID, "Paid"),
                      (REVERSED, "Reversed")]

    kind = models.CharField(max_length=12, choices=KINDS)
    name = models.CharField(max_length=40, blank=True, db_index=True)
    partner = models.ForeignKey("contacts.Partner", on_delete=models.PROTECT,
                                related_name="+")
    invoice_date = models.DateField(null=True, blank=True)
    date = models.DateField("Accounting date", null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    rate = models.DecimalField(**RATE, help_text="Company currency per unit, fixed on posting")
    payment_term = models.ForeignKey(PaymentTerm, null=True, blank=True,
                                     on_delete=models.PROTECT, related_name="+")
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name="+")
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT)
    payment_state = models.CharField(max_length=10, choices=PAYMENT_STATES, default=NOT_PAID)
    ref = models.CharField("Reference", max_length=80, blank=True,
                           help_text="Vendor's bill number, or the customer's order reference")
    origin = models.CharField("Source document", max_length=120, blank=True)
    narration = models.TextField("Terms and notes", blank=True)
    entry = models.OneToOneField(JournalEntry, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="invoice")
    reversed_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="credit_notes")
    amount_untaxed = models.DecimalField(**AMOUNT)
    amount_tax = models.DecimalField(**AMOUNT)
    amount_total = models.DecimalField(**AMOUNT)
    amount_residual = models.DecimalField(**AMOUNT)
    amount_total_company = models.DecimalField(**AMOUNT)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    posted_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")

    class Meta:
        ordering = ["-invoice_date", "-id"]

    def __str__(self):
        return self.name or f"Draft {self.get_kind_display().lower()} {self.pk}"

    def get_absolute_url(self):
        return reverse("accounting:invoice", args=[self.pk])

    @property
    def is_sale(self):
        return self.kind in (self.OUT_INVOICE, self.OUT_REFUND)

    @property
    def is_refund(self):
        return self.kind in (self.OUT_REFUND, self.IN_REFUND)

    @property
    def sign(self):
        """+1 when the partner owes us (invoice, vendor refund)."""
        return 1 if self.kind in (self.OUT_INVOICE, self.IN_REFUND) else -1

    @property
    def is_overdue(self):
        return (self.state == self.POSTED and self.payment_state in (self.NOT_PAID, self.PARTIAL)
                and self.due_date and self.due_date < timezone.localdate())

    def tax_totals(self):
        """``[(tax, base, amount)]`` per tax."""
        out = {}
        for line in self.lines.prefetch_related("taxes"):
            for tax in line.taxes.all():
                base, amount = tax.split(line.subtotal_gross)
                b, a = out.get(tax, (ZERO, ZERO))
                out[tax] = (b + base, a + amount)
        return [(t, self.currency.round(b), self.currency.round(a)) for t, (b, a) in out.items()]


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    sequence = models.PositiveIntegerField(default=10)
    product = models.ForeignKey("products.Product", null=True, blank=True,
                                on_delete=models.PROTECT, related_name="+")
    description = models.CharField(max_length=255)
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(max_digits=16, decimal_places=4, default=1)
    price_unit = models.DecimalField(max_digits=18, decimal_places=4, default=0)
    discount = models.DecimalField("Discount (%)", max_digits=6, decimal_places=2, default=0)
    taxes = models.ManyToManyField(Tax, blank=True, related_name="+")
    subtotal = models.DecimalField("Untaxed amount", **AMOUNT)
    total = models.DecimalField("Amount with taxes", **AMOUNT)
    lot_info = models.CharField(max_length=255, blank=True,
                                help_text="Lots and expiry dates delivered or received")
    expected_cost = models.DecimalField(
        max_digits=18, decimal_places=2, null=True, blank=True,
        help_text="Vendor bills: value of the billed goods at receipt cost (company "
                  "currency). The difference with the bill goes to price difference.")

    class Meta:
        ordering = ["sequence", "id"]

    def __str__(self):
        return self.description

    @property
    def subtotal_gross(self):
        """Line amount after discount, before splitting included taxes."""
        return self.quantity * self.price_unit * (1 - self.discount / 100)


class Payment(CompanyOwned):
    INBOUND, OUTBOUND = "inbound", "outbound"
    KINDS = [(INBOUND, "Receive money"), (OUTBOUND, "Send money")]
    DRAFT, POSTED, CANCELLED = "draft", "posted", "cancelled"
    STATES = [(DRAFT, "Draft"), (POSTED, "Posted"), (CANCELLED, "Cancelled")]
    METHODS = [("transfer", "Bank transfer"), ("cheque", "Cheque"), ("cash", "Cash"),
               ("card", "Card"), ("other", "Other")]

    name = models.CharField(max_length=40, blank=True)
    kind = models.CharField(max_length=10, choices=KINDS)
    partner = models.ForeignKey("contacts.Partner", on_delete=models.PROTECT, related_name="+")
    amount = models.DecimalField(**AMOUNT)
    currency = models.ForeignKey(Currency, on_delete=models.PROTECT, related_name="+")
    date = models.DateField(default=timezone.localdate)
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name="+")
    method = models.CharField(max_length=10, choices=METHODS, default="transfer")
    ref = models.CharField("Reference", max_length=80, blank=True,
                           help_text="Cheque number, transfer reference")
    state = models.CharField(max_length=10, choices=STATES, default=DRAFT)
    entry = models.OneToOneField(JournalEntry, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="payment")
    invoices = models.ManyToManyField(Invoice, blank=True, related_name="payments")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return self.name or f"Draft payment {self.pk}"

    def get_absolute_url(self):
        return reverse("accounting:payment", args=[self.pk])


class BankStatement(CompanyOwned):
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name="statements")
    name = models.CharField(max_length=60)
    date = models.DateField(default=timezone.localdate)
    balance_start = models.DecimalField(**AMOUNT)
    balance_end = models.DecimalField("Closing balance (from the bank)", **AMOUNT)
    file_name = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("accounting:statement", args=[self.pk])


class BankStatementLine(models.Model):
    statement = models.ForeignKey(BankStatement, on_delete=models.CASCADE,
                                  related_name="lines")
    date = models.DateField()
    label = models.CharField(max_length=255)
    ref = models.CharField(max_length=80, blank=True)
    partner_name = models.CharField(max_length=160, blank=True)
    partner = models.ForeignKey("contacts.Partner", null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="+")
    amount = models.DecimalField(**AMOUNT)
    entry = models.OneToOneField(JournalEntry, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="statement_line")
    is_reconciled = models.BooleanField(default=False)

    class Meta:
        ordering = ["date", "id"]

    def __str__(self):
        return f"{self.date} {self.label} {self.amount}"
