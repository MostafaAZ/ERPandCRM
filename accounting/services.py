"""Accounting business logic: chart setup, journal entries, invoices and
bills, credit notes, payments, reconciliation with exchange differences, and
the automatic entries for stock valuation."""
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import Sequence
from core.services import audit, exchange_rate

from .charts import TEMPLATES
from .signals import invoice_changed
from .models import (Account, AccountingSettings, Invoice, InvoiceLine, Journal, JournalEntry,
                     JournalItem, Payment, PaymentTerm, PaymentTermLine, Reconciliation, Tax)

ZERO = Decimal(0)
CENT = Decimal("0.01")


def r2(v):
    return Decimal(v).quantize(CENT, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------
def settings_for(company):
    return AccountingSettings.objects.filter(company=company).select_related(
        "receivable_account", "payable_account", "sale_journal", "purchase_journal",
        "stock_journal", "general_journal").first()


def require_settings(company):
    s = settings_for(company)
    if s is None:
        raise ValidationError("Accounting is not set up for this company: install a chart of "
                              "accounts first (Accounting → Settings).")
    return s


@transaction.atomic
def install_chart(company, code="eg", user=None):
    """Create the accounts, journals, taxes and payment terms of a template and
    the company's accounting settings. Existing accounts with the same code
    are kept."""
    if code not in TEMPLATES:
        raise ValidationError("Unknown chart template.")
    tpl = TEMPLATES[code]
    s, _ = AccountingSettings.objects.get_or_create(company=company)
    roles = {}
    for acode, name, name_ar, atype, rec, role in tpl["accounts"]:
        acc, _ = Account.objects.get_or_create(company=company, code=acode, defaults={
            "name": name, "name_ar": name_ar, "account_type": atype, "reconcile": rec})
        if role:
            roles[role] = acc
    for jcode, name, kind, acc_code, role in tpl["journals"]:
        j, _ = Journal.objects.get_or_create(company=company, code=jcode, defaults={
            "name": name, "kind": kind,
            "default_account": Account.objects.filter(company=company, code=acc_code).first()
            if acc_code else None})
        if role:
            setattr(s, role, j)
    for name, scope, rate, role, group, auth, default in tpl["taxes"]:
        t, _ = Tax.objects.get_or_create(company=company, name=name, defaults={
            "scope": scope, "rate": rate, "account": roles.get(role) if role else None,
            "tax_group": group, "authority_code": auth})
        if default:
            setattr(s, "default_sale_tax" if scope == Tax.SALE else "default_purchase_tax", t)
    for name, lines in tpl["payment_terms"]:
        term, created = PaymentTerm.objects.get_or_create(company=company, name=name)
        if created:
            for pct, days in lines:
                PaymentTermLine.objects.create(term=term, percent=pct, days=days)
    for role, acc in roles.items():
        field = f"{role}_account"
        if hasattr(s, field):
            setattr(s, field, acc)
    s.chart_template = code
    s.save()
    audit(user, "create", f"Installed chart of accounts '{tpl['name']}'", "ACCOUNTING",
          company=company)
    return s


# ---------------------------------------------------------------------------
# Journal entries
# ---------------------------------------------------------------------------
def check_lock(company, date, has_tax=False):
    s = settings_for(company)
    if s is None:
        return
    if s.lock_date and date <= s.lock_date:
        raise ValidationError(f"The period up to {s.lock_date:%d %b %Y} is locked. Use a later "
                              f"date.")
    if has_tax and s.tax_lock_date and date <= s.tax_lock_date:
        raise ValidationError(f"Taxes are locked up to {s.tax_lock_date:%d %b %Y} (VAT return "
                              f"filed). Use a later date.")


def rate_on(company, currency, date):
    try:
        return exchange_rate(company, currency, date)
    except LookupError:
        raise ValidationError(f"Enter an exchange rate for {currency} on or before "
                              f"{date:%d %b %Y} (Settings → Exchange rates).")


@transaction.atomic
def create_entry(company, journal, date, items, *, ref="", kind=JournalEntry.MANUAL,
                 currency=None, user=None, post=True, narration=""):
    """Create (and post) a journal entry. ``items``: dicts with ``account``
    and either ``debit``/``credit`` or ``balance`` (company currency), and
    optionally ``amount_currency``, ``partner``, ``label``, ``product``,
    ``quantity``, ``tax``, ``tax_base``, ``taxes``, ``date_maturity``.
    Rounding differences up to one cent per line go to the last line."""
    currency = currency or company.currency
    entry = JournalEntry.objects.create(company=company, journal=journal, date=date, ref=ref,
                                        kind=kind, currency=currency, created_by=user,
                                        narration=narration)
    objs = []
    for it in items:
        bal = it.get("balance")
        if bal is None:
            bal = Decimal(it.get("debit") or 0) - Decimal(it.get("credit") or 0)
        bal = r2(bal)
        if bal == 0 and not it.get("amount_currency") and not it.get("keep_zero"):
            continue
        cur = it.get("currency") or currency
        amt_cur = it.get("amount_currency")
        if cur.pk == company.currency_id or amt_cur is None:
            amt_cur = bal if cur.pk == company.currency_id else ZERO
        objs.append((JournalItem(
            entry=entry, company=company, account=it["account"], partner=it.get("partner"),
            label=(it.get("label") or "")[:255], debit=max(bal, ZERO), credit=max(-bal, ZERO),
            currency=cur, amount_currency=r2(amt_cur), date=date,
            date_maturity=it.get("date_maturity"), product=it.get("product"),
            quantity=it.get("quantity"), tax=it.get("tax"), tax_base=it.get("tax_base")),
            it.get("taxes") or []))
    if not objs:
        raise ValidationError("A journal entry needs at least one non-zero line.")
    diff = sum((o.debit - o.credit for o, _ in objs), ZERO)
    if diff and abs(diff) <= CENT * len(objs):
        last = objs[-1][0]
        b = last.debit - last.credit - diff
        last.debit, last.credit = max(b, ZERO), max(-b, ZERO)
    elif diff:
        raise ValidationError(f"The entry is not balanced (difference {diff}).")
    for o, taxes in objs:
        o.save()
        if taxes:
            o.taxes.set(taxes)
    if post:
        post_entry(user, entry)
    return entry


def post_entry(user, entry):
    if entry.state != JournalEntry.DRAFT:
        raise ValidationError("Only draft entries can be posted.")
    items = list(entry.items.select_related("account"))
    if sum((i.debit - i.credit for i in items), ZERO) != 0:
        raise ValidationError("The entry is not balanced.")
    check_lock(entry.company, entry.date, has_tax=any(i.tax_id for i in items))
    entry.name = entry.name or Sequence.next(entry.company, f"je-{entry.journal.code}",
                                             prefix=f"{entry.journal.code}/{{year}}/")
    entry.state, entry.posted_by, entry.posted_at = JournalEntry.POSTED, user, timezone.now()
    entry.save(update_fields=["name", "state", "posted_by", "posted_at"])
    for i in items:
        if i.account.reconcile:
            i.amount_residual, i.amount_residual_currency = i.debit - i.credit, i.amount_currency
            i.save(update_fields=["amount_residual", "amount_residual_currency"])
    return entry


@transaction.atomic
def reverse_entry(user, entry, date=None, ref=""):
    """Post the mirror entry and match the open items of both."""
    date = date or timezone.localdate()
    rev = create_entry(entry.company, entry.journal, date, [
        {"account": i.account, "balance": -(i.debit - i.credit),
         "amount_currency": -i.amount_currency, "currency": i.currency, "partner": i.partner,
         "label": f"Reversal: {i.label}", "product": i.product, "quantity": i.quantity,
         "tax": i.tax, "tax_base": -(i.tax_base or 0) if i.tax_id else None}
        for i in entry.items.all()], ref=ref or f"Reversal of {entry}", kind=entry.kind,
        currency=entry.currency, user=user)
    rev.reversed_entry = entry
    rev.save(update_fields=["reversed_entry"])
    for acc in {i.account for i in entry.items.all() if i.account.reconcile}:
        reconcile_items(user, list(JournalItem.objects.filter(
            entry__in=[entry, rev], account=acc, reconciled=False)))
    audit(user, "post", f"Reversed {entry} with {rev}", rev.name, company=entry.company)
    return rev


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------
@transaction.atomic
def reconcile_items(user, items, date=None):
    """Match open debit items with open credit items (oldest first) on one
    account. In a foreign currency, items are matched on the currency amount
    and any company-currency amount left once the currency amount is settled
    is booked as an exchange difference."""
    items = [i for i in items if not i.reconciled]
    if not items:
        return []
    company = items[0].company
    if len({i.account_id for i in items}) > 1:
        raise ValidationError("Only items of the same account can be matched.")
    foreign = len({i.currency_id for i in items}) == 1 and \
        items[0].currency_id != company.currency_id
    debits = sorted([i for i in items if i.amount_residual > 0 or
                     (foreign and i.amount_residual_currency > 0)],
                    key=lambda i: (i.date_maturity or i.date, i.pk))
    credits = sorted([i for i in items if i.amount_residual < 0 or
                      (foreign and i.amount_residual_currency < 0)],
                     key=lambda i: (i.date_maturity or i.date, i.pk))
    made, fx_moves = [], []
    for d in debits:
        for c in credits:
            if foreign:
                cur = min(d.amount_residual_currency, -c.amount_residual_currency)
                if cur <= 0:
                    continue
                d_part = r2(d.amount_residual * cur / d.amount_residual_currency)
                c_part = r2(-c.amount_residual * cur / -c.amount_residual_currency)
                d.amount_residual -= d_part
                c.amount_residual += c_part
                d.amount_residual_currency -= cur
                c.amount_residual_currency += cur
                amount = min(d_part, c_part)
                if d_part != c_part:
                    fx_moves.append((d, d_part - c_part))
            else:
                amount = min(d.amount_residual, -c.amount_residual)
                if amount <= 0:
                    continue
                d.amount_residual -= amount
                c.amount_residual += amount
                cur = amount
            made.append(Reconciliation.objects.create(
                company=company, debit_item=d, credit_item=c, amount=amount,
                amount_currency=cur, date=date or timezone.localdate(), created_by=user))
            if (d.amount_residual <= 0 and not foreign) or \
                    (foreign and d.amount_residual_currency <= 0):
                break
    touched = {i.pk: i for i in debits + credits}.values()
    for i in touched:
        i.reconciled = i.amount_residual == 0 and i.amount_residual_currency == 0
        i.save(update_fields=["amount_residual", "amount_residual_currency", "reconciled"])
    for item, diff in fx_moves:
        _book_exchange_difference(user, item, diff, date)
    if foreign:
        for i in touched:
            if i.amount_residual_currency == 0 and i.amount_residual != 0:
                _exchange_difference(user, i, date)
    _refresh_invoices(touched)
    return made


def _exchange_difference(user, item, date=None):
    """Clear what is left in company currency on a settled foreign item."""
    s = require_settings(item.company)
    left = item.amount_residual
    date = date or timezone.localdate()
    gain = left < 0  # a credit left on a receivable/payable: we gain
    other = s.exchange_gain_account if gain else s.exchange_loss_account
    entry = create_entry(item.company, s.general_journal, date, [
        {"account": item.account, "balance": -left, "currency": item.currency,
         "amount_currency": ZERO, "partner": item.partner, "keep_zero": True,
         "label": f"Exchange difference on {item.entry}"},
        {"account": other, "balance": left, "label": f"Exchange difference on {item.entry}"},
    ], ref=f"Exchange difference {item.entry}", kind=JournalEntry.EXCHANGE, user=user)
    fx = entry.items.get(account=item.account)
    fx.amount_residual, fx.amount_residual_currency, fx.reconciled = ZERO, ZERO, True
    fx.save(update_fields=["amount_residual", "amount_residual_currency", "reconciled"])
    Reconciliation.objects.create(
        company=item.company, debit_item=item if left > 0 else fx,
        credit_item=fx if left > 0 else item, amount=abs(left), amount_currency=ZERO,
        date=date, created_by=user)
    item.amount_residual, item.reconciled = ZERO, True
    item.save(update_fields=["amount_residual", "reconciled"])
    return entry


def _book_exchange_difference(user, item, diff, date=None):
    """A foreign match where the two sides were booked at different rates:
    ``diff`` > 0 means the debit side was worth more (a loss)."""
    s = require_settings(item.company)
    other = s.exchange_loss_account if diff > 0 else s.exchange_gain_account
    label = f"Exchange difference on {item.entry}"
    entry = create_entry(item.company, s.general_journal, date or timezone.localdate(), [
        {"account": item.account, "balance": -diff, "currency": item.currency,
         "amount_currency": ZERO, "partner": item.partner, "keep_zero": True, "label": label},
        {"account": other, "balance": diff, "label": label},
    ], ref=label, kind=JournalEntry.EXCHANGE, user=user)
    fx = entry.items.get(account=item.account)
    fx.amount_residual, fx.amount_residual_currency, fx.reconciled = ZERO, ZERO, True
    fx.save(update_fields=["amount_residual", "amount_residual_currency", "reconciled"])
    return entry


def _refresh_invoices(items):
    for inv in Invoice.objects.filter(entry__items__in=[i.pk for i in items]).distinct():
        update_payment_state(inv)


def update_payment_state(inv):
    if inv.state != Invoice.POSTED or inv.entry_id is None:
        return inv
    open_items = inv.entry.items.filter(account__reconcile=True,
                                        account__account_type__in=[Account.RECEIVABLE,
                                                                   Account.PAYABLE])
    residual = abs(sum((i.amount_residual_currency for i in open_items), ZERO)) \
        if inv.currency_id != inv.company.currency_id else \
        abs(sum((i.amount_residual for i in open_items), ZERO))
    inv.amount_residual = residual
    if residual == 0:
        reversed_ = inv.credit_notes.filter(state=Invoice.POSTED).exists() and \
            not inv.payments.filter(state=Payment.POSTED).exists()
        inv.payment_state = Invoice.REVERSED if reversed_ else Invoice.PAID
    elif residual < inv.amount_total:
        inv.payment_state = Invoice.PARTIAL
    else:
        inv.payment_state = Invoice.NOT_PAID
    inv.save(update_fields=["amount_residual", "payment_state"])
    return inv


# ---------------------------------------------------------------------------
# Invoices, bills and credit notes
# ---------------------------------------------------------------------------
def default_journal(company, kind):
    s = require_settings(company)
    return s.sale_journal if kind in (Invoice.OUT_INVOICE, Invoice.OUT_REFUND) \
        else s.purchase_journal


def default_line_account(company, kind, product=None):
    s = require_settings(company)
    sale = kind in (Invoice.OUT_INVOICE, Invoice.OUT_REFUND)
    if product is not None and product.product_type == product.GOODS and not sale:
        return s.stock_input_account
    return s.income_account if sale else s.expense_account


def default_taxes(company, kind):
    s = require_settings(company)
    t = s.default_sale_tax if kind in (Invoice.OUT_INVOICE, Invoice.OUT_REFUND) \
        else s.default_purchase_tax
    return [t] if t else []


@transaction.atomic
def create_invoice(company, kind, partner, lines, *, user=None, currency=None,
                   invoice_date=None, payment_term=None, ref="", origin="", narration="",
                   reversed_of=None):
    """Create a draft invoice, bill or credit note. ``lines``: dicts with
    ``description``, ``quantity``, ``price_unit`` and optionally
    ``product``, ``account``, ``discount``, ``taxes`` (default: the
    company's default tax for goods and services), ``lot_info``,
    ``expected_cost``."""
    require_settings(company)
    inv = Invoice.objects.create(
        company=company, kind=kind, partner=partner.commercial_partner,
        currency=currency or company.currency, invoice_date=invoice_date,
        payment_term=payment_term, journal=default_journal(company, kind), ref=ref,
        origin=origin, narration=narration, created_by=user, reversed_of=reversed_of)
    for n, ln in enumerate(lines, start=1):
        add_invoice_line(inv, **ln, sequence=n * 10)
    compute_invoice(inv)
    audit(user, "create", f"Created {inv.get_kind_display().lower()} for {partner}",
          f"INV-{inv.pk}", company=company)
    invoice_changed.send(sender=Invoice, invoice=inv)
    return inv


def add_invoice_line(inv, *, description="", quantity=1, price_unit=0, product=None,
                     account=None, discount=0, taxes=None, lot_info="", expected_cost=None,
                     sequence=10):
    line = InvoiceLine.objects.create(
        invoice=inv, sequence=sequence, product=product,
        description=description or (product.name if product else ""),
        account=account or default_line_account(inv.company, inv.kind, product),
        quantity=Decimal(quantity), price_unit=Decimal(price_unit), discount=Decimal(discount),
        lot_info=lot_info[:255], expected_cost=expected_cost)
    line.taxes.set(default_taxes(inv.company, inv.kind) if taxes is None else taxes)
    return line


def compute_invoice(inv):
    """Line and header totals in the invoice currency."""
    cur = inv.currency
    untaxed = tax_total = ZERO
    for line in inv.lines.prefetch_related("taxes"):
        gross = line.subtotal_gross
        base, tax = gross, ZERO
        for t in line.taxes.all():
            b, a = t.split(gross)
            base = b if t.price_include else base
            tax += a
        line.subtotal, line.total = cur.round(base), cur.round(base + tax)
        line.save(update_fields=["subtotal", "total"])
        untaxed += line.subtotal
    for _t, _b, a in inv.tax_totals():
        tax_total += a
    inv.amount_untaxed, inv.amount_tax = untaxed, tax_total
    inv.amount_total = untaxed + tax_total
    if inv.state == Invoice.DRAFT:
        inv.amount_residual = inv.amount_total
    inv.save(update_fields=["amount_untaxed", "amount_tax", "amount_total", "amount_residual"])
    return inv


@transaction.atomic
def post_invoice(user, inv, date=None):
    """Validate a draft: fix the rate, number it and post its journal entry.

    Customer invoice: Dr receivable / Cr revenue and output VAT.
    Vendor bill: Dr expense (goods: goods received not billed, at receipt
    cost, with the difference to price differences) and input VAT / Cr
    payable. Credit notes post the opposite."""
    Invoice.objects.select_for_update().filter(pk=inv.pk).first()  # lock the row
    inv.refresh_from_db()
    if inv.state != Invoice.DRAFT:
        raise ValidationError("Only drafts can be validated.")
    lines = list(inv.lines.select_related("account", "product").prefetch_related("taxes"))
    if not lines:
        raise ValidationError("Add at least one line.")
    s = require_settings(inv.company)
    compute_invoice(inv)
    if inv.amount_total < 0:
        raise ValidationError("The total cannot be negative: use a credit note instead.")
    inv.invoice_date = inv.invoice_date or date or timezone.localdate()
    inv.date = date or inv.invoice_date
    if inv.kind in (Invoice.IN_INVOICE, Invoice.IN_REFUND) and not inv.ref:
        raise ValidationError("Enter the vendor's bill reference.")
    if inv.kind == Invoice.IN_INVOICE and Invoice.objects.filter(
            company=inv.company, kind=inv.kind, partner=inv.partner, ref=inv.ref,
            state=Invoice.POSTED).exclude(pk=inv.pk).exists():
        raise ValidationError(f"Bill {inv.ref} of {inv.partner} is already recorded.")
    cur, company = inv.currency, inv.company
    rate = rate_on(company, cur, inv.invoice_date)
    inv.rate = rate
    # Document sign: +1 adds to revenue / expense, -1 for credit notes.
    d = -1 if inv.is_refund else 1
    sale = inv.is_sale
    items = []
    for ln in lines:
        amt_cur = ln.subtotal
        bal = r2(amt_cur * rate)
        side = -1 if sale else 1  # revenue is a credit, expense a debit
        label = ln.description
        if ln.expected_cost is not None and not sale:
            expected = r2(ln.expected_cost)
            items.append({"account": ln.account, "balance": side * d * expected,
                          "amount_currency": side * d * amt_cur, "currency": cur,
                          "label": label, "product": ln.product, "quantity": ln.quantity,
                          "partner": inv.partner, "taxes": list(ln.taxes.all())})
            if bal != expected:
                items.append({"account": s.price_difference_account,
                              "balance": side * d * (bal - expected),
                              "label": f"Price difference: {label}", "product": ln.product,
                              "partner": inv.partner})
        else:
            items.append({"account": ln.account, "balance": side * d * bal,
                          "amount_currency": side * d * amt_cur, "currency": cur,
                          "label": label, "product": ln.product, "quantity": ln.quantity,
                          "partner": inv.partner, "taxes": list(ln.taxes.all())})
    for tax, base, amount in inv.tax_totals():
        if tax.account_id is None or amount == 0:
            continue
        items.append({"account": tax.account, "balance": (-1 if sale else 1) * d * r2(
            amount * rate), "amount_currency": (-1 if sale else 1) * d * amount,
            "currency": cur, "label": tax.name, "tax": tax,
            "tax_base": r2(base * rate) * d, "partner": inv.partner})
    partner_acc = s.receivable_account if sale else s.payable_account
    term = inv.payment_term
    parts = term.schedule(inv.amount_total, inv.invoice_date) if term else \
        [(inv.due_date or inv.invoice_date, inv.amount_total)]
    inv.due_date = max(p[0] for p in parts)
    total_company = -sum((it["balance"] for it in items), ZERO)
    left = total_company
    for k, (due, part) in enumerate(parts):
        pb = left if k == len(parts) - 1 else r2(part * rate) * (1 if total_company >= 0 else -1)
        left -= pb
        items.append({"account": partner_acc, "balance": pb,
                      "amount_currency": (1 if total_company >= 0 else -1) * part,
                      "currency": cur, "partner": inv.partner, "date_maturity": due,
                      "label": inv.ref or inv.origin or ""})
    journal = inv.journal
    inv.name = Sequence.next(company, f"inv-{inv.kind}", prefix={
        Invoice.OUT_INVOICE: "INV/{year}/", Invoice.OUT_REFUND: "RINV/{year}/",
        Invoice.IN_INVOICE: "BILL/{year}/", Invoice.IN_REFUND: "RBILL/{year}/"}[inv.kind])
    entry = create_entry(company, journal, inv.date, items, ref=inv.name, user=user,
                         kind=JournalEntry.INVOICE, currency=cur)
    entry.name = inv.name
    entry.save(update_fields=["name"])
    inv.entry, inv.state, inv.posted_by = entry, Invoice.POSTED, user
    inv.amount_total_company = abs(total_company)
    inv.amount_residual = inv.amount_total
    inv.save()
    audit(user, "post", f"Validated {inv.get_kind_display().lower()} {inv} "
                        f"({inv.amount_total:,.2f} {cur})", inv.name, company=company)
    if inv.reversed_of_id and inv.reversed_of.state == Invoice.POSTED:
        acc = partner_acc
        reconcile_items(user, list(JournalItem.objects.filter(
            entry__in=[inv.entry_id, inv.reversed_of.entry_id], account=acc, reconciled=False)))
    invoice_changed.send(sender=Invoice, invoice=inv)
    return inv


@transaction.atomic
def cancel_invoice(user, inv):
    if inv.state == Invoice.POSTED:
        raise ValidationError("A validated invoice cannot be cancelled: issue a credit note.")
    inv.state = Invoice.CANCELLED
    inv.save(update_fields=["state"])
    audit(user, "cancel", f"Cancelled draft {inv}", f"INV-{inv.pk}", company=inv.company)
    invoice_changed.send(sender=Invoice, invoice=inv)
    return inv


@transaction.atomic
def create_credit_note(user, inv, lines=None, reason=""):
    """A draft credit note for some or all lines of a posted invoice or bill.
    ``lines``: [(invoice_line, quantity)]; default: everything."""
    if inv.state != Invoice.POSTED or inv.is_refund:
        raise ValidationError("Credit notes are issued against validated invoices or bills.")
    kind = Invoice.OUT_REFUND if inv.is_sale else Invoice.IN_REFUND
    rows = lines if lines is not None else [(ln, ln.quantity) for ln in inv.lines.all()]
    data = []
    for ln, qty in rows:
        qty = Decimal(qty)
        if qty <= 0:
            continue
        if qty > ln.quantity:
            raise ValidationError(f"Cannot credit more than invoiced on {ln.description}.")
        data.append({"description": ln.description, "quantity": qty,
                     "price_unit": ln.price_unit, "product": ln.product, "account": ln.account,
                     "discount": ln.discount, "taxes": list(ln.taxes.all()),
                     "lot_info": ln.lot_info,
                     "expected_cost": r2(ln.expected_cost * qty / ln.quantity)
                     if ln.expected_cost is not None else None})
    if not data:
        raise ValidationError("Select what to credit.")
    return create_invoice(inv.company, kind, inv.partner, data, user=user,
                          currency=inv.currency, ref=inv.ref if not inv.is_sale else "",
                          origin=f"{inv.name}" + (f": {reason}" if reason else ""),
                          reversed_of=inv, payment_term=None)


# ---------------------------------------------------------------------------
# Payments
# ---------------------------------------------------------------------------
@transaction.atomic
def create_payment(user, company, kind, partner, amount, journal, *, currency=None,
                   date=None, ref="", method="transfer", invoices=(), post=True):
    amount = r2(amount)
    if amount <= 0:
        raise ValidationError("The amount must be greater than zero.")
    if journal.kind not in (journal.BANK, journal.CASH) or journal.default_account_id is None:
        raise ValidationError("Choose a bank or cash journal.")
    pay = Payment.objects.create(company=company, kind=kind, partner=partner.commercial_partner,
                                 amount=amount, currency=currency or journal.currency or
                                 company.currency, date=date or timezone.localdate(),
                                 journal=journal, ref=ref, method=method, created_by=user)
    pay.invoices.set(invoices)
    if post:
        post_payment(user, pay)
    return pay


@transaction.atomic
def post_payment(user, pay):
    if pay.state != Payment.DRAFT:
        raise ValidationError("Only draft payments can be posted.")
    s = require_settings(pay.company)
    rate = rate_on(pay.company, pay.currency, pay.date)
    bal = r2(pay.amount * rate)
    inbound = pay.kind == Payment.INBOUND
    partner_acc = s.receivable_account if inbound else s.payable_account
    if pay.invoices.exists():
        partner_acc = s.receivable_account if pay.invoices.first().is_sale \
            else s.payable_account
    sign = 1 if inbound else -1
    entry = create_entry(pay.company, pay.journal, pay.date, [
        {"account": pay.journal.default_account, "balance": sign * bal,
         "amount_currency": sign * pay.amount, "currency": pay.currency,
         "partner": pay.partner, "label": pay.ref or "Payment"},
        {"account": partner_acc, "balance": -sign * bal, "amount_currency": -sign * pay.amount,
         "currency": pay.currency, "partner": pay.partner, "label": pay.ref or "Payment"},
    ], ref=pay.ref, kind=JournalEntry.PAYMENT, currency=pay.currency, user=user)
    pay.name, pay.entry, pay.state = entry.name, entry, Payment.POSTED
    pay.save(update_fields=["name", "entry", "state"])
    audit(user, "post", f"Posted payment {pay} ({pay.amount:,.2f} {pay.currency}) "
                        f"{'from' if inbound else 'to'} {pay.partner}", pay.name,
          company=pay.company)
    invs = list(pay.invoices.filter(state=Invoice.POSTED))
    if invs:
        pay_item = entry.items.get(account=partner_acc)
        open_items = list(JournalItem.objects.filter(
            entry__invoice__in=invs, account=partner_acc, reconciled=False))
        reconcile_items(user, open_items + [pay_item], date=pay.date)
    return pay


def register_payment(user, invoices, journal, *, amount=None, date=None, ref="",
                     method="transfer"):
    """Pay one or more posted invoices of one partner (in their currency)."""
    invoices = list(invoices)
    if not invoices:
        raise ValidationError("Select invoices to pay.")
    first = invoices[0]
    if any(i.partner_id != first.partner_id or i.currency_id != first.currency_id
           or i.is_sale != first.is_sale or i.state != Invoice.POSTED for i in invoices):
        raise ValidationError("Pay validated documents of one partner and one currency "
                              "together.")
    due = sum((i.amount_residual * i.sign for i in invoices), ZERO)
    amount = Decimal(amount) if amount is not None else abs(due)
    kind = Payment.INBOUND if due > 0 else Payment.OUTBOUND
    return create_payment(user, first.company, kind, first.partner, amount, journal,
                          currency=first.currency, date=date, ref=ref, method=method,
                          invoices=invoices)


def open_items(company, partner=None, kind="receivable"):
    qs = JournalItem.objects.filter(company=company, account__account_type=kind,
                                    entry__state=JournalEntry.POSTED, reconciled=False)
    if partner is not None:
        qs = qs.filter(partner=partner.commercial_partner)
    return qs


def partner_balance(company, partner, kind="receivable"):
    """Open amount (company currency): positive = owed to us for receivables,
    owed by us for payables."""
    total = open_items(company, partner, kind).aggregate(t=Sum("amount_residual"))["t"] or ZERO
    return total if kind == "receivable" else -total


# ---------------------------------------------------------------------------
# Stock valuation entries (listener of inventory.signals.stock_valued)
# ---------------------------------------------------------------------------
def on_stock_valued(sender, layer, move, kind, **kw):
    s = settings_for(layer.company)
    if s is None or s.stock_journal_id is None:
        return
    value = layer.value
    stock, partner = s.stock_account, getattr(move.picking, "partner", None) \
        if move.picking_id else None
    label = layer.description or str(layer.product)
    if kind == "landed_cost":
        in_stock, sold = kw.get("in_stock", ZERO), kw.get("sold", ZERO)
        if layer.value < 0:  # the companion "already delivered" layer: posted with the main
            layer.accounted = True
            layer.save(update_fields=["accounted"])
            return
        items = [{"account": stock, "balance": in_stock, "label": label},
                 {"account": s.cogs_account, "balance": sold, "label": label},
                 {"account": s.landed_cost_account, "balance": -(in_stock + sold),
                  "label": label}]
    else:
        other = {
            "receipt": s.stock_input_account, "delivery": s.cogs_account,
            "return_in": s.cogs_account, "return_out": s.stock_input_account,
            "adjustment": s.inventory_loss_account, "scrap": s.scrap_account,
        }.get(kind, s.inventory_loss_account)
        items = [{"account": stock, "balance": value, "label": label,
                  "product": layer.product, "quantity": layer.quantity},
                 {"account": other, "balance": -value, "label": label, "partner": partner,
                  "product": layer.product, "quantity": layer.quantity}]
    if not any(r2(i["balance"]) for i in items):
        return
    date = timezone.localdate(layer.date) if layer.date else timezone.localdate()
    s_lock = s.lock_date
    if s_lock and date <= s_lock:
        date = s_lock + timedelta(days=1)
    create_entry(layer.company, s.stock_journal, date, items, ref=label,
                 kind=JournalEntry.STOCK, user=None)
    layer.accounted = True
    layer.save(update_fields=["accounted"])


def account_balance(company, accounts=None, date_from=None, date_to=None, types=None):
    qs = JournalItem.objects.filter(company=company, entry__state=JournalEntry.POSTED)
    if accounts is not None:
        qs = qs.filter(account__in=accounts)
    if types:
        qs = qs.filter(account__account_type__in=types)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    agg = qs.aggregate(d=Sum("debit"), c=Sum("credit"))
    return (agg["d"] or ZERO) - (agg["c"] or ZERO)


def journal_items_for(company, q=None):
    qs = JournalItem.objects.filter(company=company, entry__state=JournalEntry.POSTED)
    return qs.filter(q) if q is not None else qs


__all__ = ["install_chart", "create_entry", "post_entry", "reverse_entry", "reconcile_items",
           "create_invoice", "post_invoice", "create_credit_note", "register_payment",
           "create_payment", "partner_balance", "on_stock_valued", "Q", "defaultdict"]
