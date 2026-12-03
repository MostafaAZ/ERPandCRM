"""Bank statements: import from the bank's file, then match each line with
payments already recorded, with open invoices and bills (which records the
payment), or with another account (bank charges, interest)."""
import csv
import io
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from contacts.models import Partner
from core.services import audit

from . import services as S
from .models import (BankStatement, BankStatementLine, Invoice, JournalEntry, JournalItem)

ZERO = Decimal(0)
COLUMNS = {
    "date": ["date", "value date", "booking date", "transaction date"],
    "label": ["description", "label", "details", "narrative", "memo", "particulars"],
    "ref": ["reference", "ref", "cheque", "cheque no", "transaction id"],
    "partner": ["partner", "payee", "payer", "counterparty", "beneficiary", "name"],
    "amount": ["amount", "net amount"],
    "debit": ["debit", "withdrawal", "withdrawals", "money out", "paid out"],
    "credit": ["credit", "deposit", "deposits", "money in", "paid in"],
}


def _num(v):
    if v in (None, ""):
        return None
    s = str(v).replace(",", "").strip()
    neg = s.startswith("(") and s.endswith(")")
    try:
        n = Decimal(s.strip("()"))
    except InvalidOperation:
        return None
    return -n if neg else n


def _date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(str(v).strip(), fmt).date()
        except ValueError:
            continue
    return None


def read_rows(uploaded):
    name = uploaded.name.lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        rows = list(load_workbook(uploaded, read_only=True, data_only=True).active.iter_rows(
            values_only=True))
        if not rows:
            return [], []
        headers = [str(h or "").strip() for h in rows[0]]
        return headers, [dict(zip(headers, r)) for r in rows[1:]
                         if any(c not in (None, "") for c in r)]
    if name.endswith(".csv"):
        text = uploaded.read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        return [h.strip() for h in reader.fieldnames or []], [
            {(k or "").strip(): v for k, v in r.items()} for r in reader]
    raise ValidationError("Upload the statement as Excel (.xlsx) or CSV.")


def map_columns(headers):
    lookup = {h.lower().strip(): h for h in headers}
    return {f: next((lookup[a] for a in aliases if a in lookup), None)
            for f, aliases in COLUMNS.items()}


@transaction.atomic
def import_statement(company, user, journal, uploaded, *, name="", balance_start=None,
                     balance_end=None):
    """Create a statement from a CSV or Excel export. Lines already imported
    for this journal (same date, amount, label and reference) are skipped."""
    if journal.kind not in (journal.BANK, journal.CASH):
        raise ValidationError("Choose a bank or cash journal.")
    headers, rows = read_rows(uploaded)
    cols = map_columns(headers)
    if not cols["date"] or not (cols["amount"] or cols["debit"] or cols["credit"]):
        raise ValidationError("The file needs a date column and an amount column (or debit "
                              "and credit columns).")
    lines, skipped, bad = [], 0, []
    for i, r in enumerate(rows, start=2):
        d = _date(r.get(cols["date"]))
        if cols["amount"]:
            amt = _num(r.get(cols["amount"]))
        else:
            amt = (_num(r.get(cols["credit"])) or ZERO) - (_num(r.get(cols["debit"])) or ZERO)
        if d is None or amt is None:
            bad.append(i)
            continue
        label = str(r.get(cols["label"]) or "").strip()[:255] if cols["label"] else ""
        ref = str(r.get(cols["ref"]) or "").strip()[:80] if cols["ref"] else ""
        if BankStatementLine.objects.filter(statement__journal=journal, date=d, amount=amt,
                                            label=label, ref=ref).exists():
            skipped += 1
            continue
        lines.append({"date": d, "amount": amt, "label": label or ref or "Bank line",
                      "ref": ref, "partner_name": str(r.get(cols["partner"]) or "").strip()[:160]
                      if cols["partner"] else ""})
    if bad:
        raise ValidationError(f"Rows without a readable date or amount: "
                              f"{', '.join(map(str, bad[:20]))}.")
    if not lines:
        raise ValidationError("No new lines in this file." if skipped else "The file is empty.")
    last = BankStatement.objects.filter(journal=journal).order_by("-date", "-id").first()
    start = Decimal(balance_start) if balance_start is not None else (
        last.balance_end if last else ZERO)
    total = sum((ln["amount"] for ln in lines), ZERO)
    st = BankStatement.objects.create(
        company=company, journal=journal, name=name or f"{journal.code} "
        f"{max(ln['date'] for ln in lines):%Y-%m-%d}", date=max(ln["date"] for ln in lines),
        balance_start=start, balance_end=Decimal(balance_end) if balance_end is not None
        else start + total, file_name=uploaded.name[:200], created_by=user)
    partners = {p.name.lower(): p for p in Partner.objects.for_company(company).filter(
        parent=None)}
    BankStatementLine.objects.bulk_create([BankStatementLine(
        statement=st, partner=partners.get(ln["partner_name"].lower()), **ln) for ln in lines])
    audit(user, "import", f"Imported bank statement {st} ({len(lines)} lines, {skipped} "
                          f"already imported)", st.name, company=company)
    st.skipped = skipped
    return st


def statement_difference(st):
    total = st.lines.aggregate(t=Sum("amount"))["t"] or ZERO
    return st.balance_start + total - st.balance_end


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
def _foreign(journal):
    return journal.currency_id and journal.currency_id != journal.company.currency_id


def _item_amount(item, journal):
    return item.amount_currency if _foreign(journal) else item.debit - item.credit


def outstanding_items(journal):
    """Bank-account items posted but not yet matched to a statement line."""
    return JournalItem.objects.filter(
        account=journal.default_account, entry__state=JournalEntry.POSTED,
        statement_line__isnull=True, entry__reversed_entry__isnull=True,
        entry__reversals__isnull=True).select_related("entry", "partner").order_by("date", "id")


def suggestions(line, limit=5):
    """Likely matches for a statement line: recorded payments of the same
    amount near the date, and open invoices or bills for that amount."""
    journal = line.statement.journal
    items = [it for it in outstanding_items(journal).filter(
        date__gte=line.date - timedelta(days=20), date__lte=line.date + timedelta(days=20))
        if _item_amount(it, journal) == line.amount]
    items.sort(key=lambda it: (abs((it.date - line.date).days), it.pk))
    kinds = [Invoice.OUT_INVOICE, Invoice.IN_REFUND] if line.amount > 0 \
        else [Invoice.IN_INVOICE, Invoice.OUT_REFUND]
    cur = journal.currency or journal.company.currency
    invs = Invoice.objects.for_company(line.statement.company).filter(
        state=Invoice.POSTED, kind__in=kinds, currency=cur).exclude(
        payment_state=Invoice.PAID).select_related("partner")
    if line.partner_id:
        invs = invs.filter(partner=line.partner)
    text = f"{line.label} {line.ref}".lower()
    scored = []
    for inv in invs:
        score = 0
        if inv.amount_residual == abs(line.amount):
            score += 2
        if inv.name and inv.name.lower() in text or inv.ref and inv.ref.lower() in text:
            score += 3
        if inv.partner.name.lower() in text or (line.partner_name and
                                                line.partner_name.lower() in
                                                inv.partner.name.lower()):
            score += 1
        if score >= 2:
            scored.append((score, inv))
    scored.sort(key=lambda s: (-s[0], s[1].invoice_date or date.min))
    return items[:limit], [inv for _, inv in scored[:limit]]


def _check_open(line):
    if line.is_reconciled:
        raise ValidationError("This line is already matched.")


def _close(user, line, items, what):
    JournalItem.objects.filter(pk__in=[i.pk for i in items]).update(statement_line=line)
    line.is_reconciled = True
    line.save(update_fields=["is_reconciled", "entry"])
    audit(user, "reconcile", f"Matched bank line {line.date} {line.amount} with {what}",
          line.statement.name, company=line.statement.company)
    return line


@transaction.atomic
def match_items(user, line, items):
    """Match with payments (or other bank entries) already posted."""
    _check_open(line)
    journal = line.statement.journal
    items = list(items)
    if not items:
        raise ValidationError("Select the entries that match this line.")
    if any(i.account_id != journal.default_account_id or i.statement_line_id for i in items):
        raise ValidationError("Select open items of this bank account.")
    total = sum((_item_amount(i, journal) for i in items), ZERO)
    if total != line.amount:
        raise ValidationError(f"The selected entries total {total:,.2f}, not "
                              f"{line.amount:,.2f}.")
    return _close(user, line, items, ", ".join(i.entry.name for i in items))


@transaction.atomic
def match_invoices(user, line, invoices):
    """Record the payment of open invoices or bills and match it."""
    _check_open(line)
    journal = line.statement.journal
    pay = S.register_payment(user, invoices, journal, amount=abs(line.amount), date=line.date,
                             ref=line.ref or line.label[:80])
    expected = 1 if line.amount > 0 else -1
    if (1 if pay.kind == pay.INBOUND else -1) != expected:
        raise ValidationError("Money in pays customer invoices and money out pays vendor "
                              "bills.")
    items = list(pay.entry.items.filter(account=journal.default_account))
    line.partner = line.partner or pay.partner
    line.save(update_fields=["partner"])
    return _close(user, line, items, f"payment {pay}")


@transaction.atomic
def write_off(user, line, account, label="", partner=None):
    """Book the line against another account (bank charges, interest)."""
    _check_open(line)
    journal = line.statement.journal
    company = journal.company
    cur = journal.currency or company.currency
    rate = S.rate_on(company, cur, line.date)
    bal = (line.amount * rate).quantize(Decimal("0.01"))
    text = label or line.label
    entry = S.create_entry(company, journal, line.date, [
        {"account": journal.default_account, "balance": bal, "amount_currency": line.amount,
         "currency": cur, "label": text, "partner": partner},
        {"account": account, "balance": -bal, "amount_currency": -line.amount,
         "currency": cur, "label": text, "partner": partner},
    ], ref=line.ref or line.statement.name, kind=JournalEntry.STATEMENT, currency=cur, user=user)
    line.entry = entry
    return _close(user, line, list(entry.items.filter(account=journal.default_account)),
                  f"{account}")


@transaction.atomic
def unmatch(user, line):
    """Undo a match. A write-off entry is reversed; payments stay recorded."""
    if not line.is_reconciled:
        return line
    JournalItem.objects.filter(statement_line=line).update(statement_line=None)
    if line.entry_id:
        # The write-off and its reversal cancel out and leave the outstanding list.
        S.reverse_entry(user, line.entry, line.date, ref=f"Undo {line.entry.name}")
        line.entry = None
    line.is_reconciled = False
    line.save(update_fields=["is_reconciled", "entry"])
    audit(user, "reconcile", f"Unmatched bank line {line.date} {line.amount}",
          line.statement.name, company=line.statement.company)
    return line
