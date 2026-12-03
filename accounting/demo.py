"""Demo accounting setup: the Egyptian chart, VAT and journals."""
from .services import install_chart, settings_for


def seed(company, stdout):
    if settings_for(company) is None:
        install_chart(company, "eg")
        stdout.write("Accounting: Egyptian chart of accounts and VAT installed.")


def redate_stock_entries(company):
    """The inventory demo back-dates its transfers after validating them;
    give their stock entries the same date, as if posted on the day."""
    from django.utils import timezone

    from inventory.models import Picking

    from .models import JournalEntry, JournalItem

    for p in Picking.objects.for_company(company).filter(state=Picking.DONE,
                                                         done_at__isnull=False):
        when = timezone.localdate(p.done_at)
        entries = JournalEntry.objects.filter(company=company, kind=JournalEntry.STOCK,
                                              ref=p.name).exclude(date=when)
        ids = list(entries.values_list("pk", flat=True))
        if ids:
            JournalEntry.objects.filter(pk__in=ids).update(date=when)
            JournalItem.objects.filter(entry_id__in=ids).update(date=when)


def seed_opening(company, stdout):
    """The inventory demo's opening stock arrived without vendor bills: book
    it as opening balance (goods received not billed against retained
    earnings), as a migration would."""
    from collections import defaultdict

    from inventory.models import Picking

    from .models import Account, JournalEntry, JournalItem
    from .services import create_entry, settings_for

    s = settings_for(company)
    if s is None or JournalEntry.objects.filter(company=company,
                                                kind=JournalEntry.OPENING).exists():
        return
    names = list(Picking.objects.for_company(company).filter(origin="Opening stock")
                 .values_list("name", flat=True))
    equity = Account.objects.filter(company=company, account_type=Account.EQUITY,
                                    code="3200").first()
    journal = s.general_journal
    if not names or equity is None or journal is None:
        return
    by_date = defaultdict(lambda: 0)
    for it in JournalItem.objects.filter(entry__ref__in=names, account=s.stock_input_account,
                                         entry__state=JournalEntry.POSTED):
        by_date[it.date] += it.credit - it.debit
    for d, amount in sorted(by_date.items()):
        if amount:
            create_entry(company, journal, d, [
                {"account": s.stock_input_account, "balance": amount,
                 "label": "Opening stock (demo migration)"},
                {"account": equity, "balance": -amount,
                 "label": "Opening stock (demo migration)"}],
                ref="Opening balance", kind=JournalEntry.OPENING)
    stdout.write("Accounting: opening stock booked against retained earnings.")


def seed_bank(company, stdout):
    """A bank statement for the last days: the customer payment recorded by
    the sales demo, a transfer for an open invoice and a bank charge, left to
    match on the statement screen."""
    from datetime import timedelta

    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.utils import timezone

    from . import bank as B
    from .models import BankStatement, Invoice, Journal

    journal = Journal.objects.for_company(company).filter(kind=Journal.BANK).first()
    if journal is None or BankStatement.objects.filter(journal=journal).exists():
        return
    today = timezone.localdate()
    rows = ["Date,Description,Reference,Payee,Debit,Credit"]
    for it in B.outstanding_items(journal)[:5]:
        amt = it.debit - it.credit
        rows.append(f"{it.date},Incoming transfer,{it.entry.ref or ''},{it.partner or ''},"
                    f"{'' if amt > 0 else -amt},{amt if amt > 0 else ''}")
    inv = Invoice.objects.for_company(company).filter(
        kind=Invoice.OUT_INVOICE, state=Invoice.POSTED).exclude(
        payment_state=Invoice.PAID).order_by("invoice_date").first()
    if inv:
        rows.append(f"{today - timedelta(days=1)},"
                    f"Transfer {inv.name},{inv.name},{inv.partner},,{inv.amount_residual}")
    rows.append(f"{today},Account maintenance fee,,,85.50,")
    B.import_statement(company, None, journal, SimpleUploadedFile(
        "bank-statement-demo.csv", "\n".join(rows).encode()), balance_start=0)
    stdout.write(f"Accounting: bank statement with {len(rows) - 1} lines to match.")
