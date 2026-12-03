"""Financial reports from posted journal items: trial balance, general
ledger, profit and loss, balance sheet, aged receivables and payables, and
the tax (VAT) summary. Amounts are in company currency. The fiscal year is
the calendar year: income and expense accounts start each year at zero, and
earlier years' results appear in equity as retained earnings."""
from collections import OrderedDict, defaultdict
from datetime import date
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from .models import Account, JournalEntry, JournalItem, Tax

ZERO = Decimal(0)


def posted(company):
    return JournalItem.objects.filter(company=company, entry__state=JournalEntry.POSTED)


def year_start(d):
    return date(d.year, 1, 1)


def _sums(qs):
    out = defaultdict(lambda: [ZERO, ZERO])
    for r in qs.values("account_id").annotate(d=Sum("debit"), c=Sum("credit")):
        out[r["account_id"]] = [_q(r["d"]), _q(r["c"])]
    return out


def _q(v):
    """Sums come back from some databases with long decimals: keep cents."""
    return (v or ZERO).quantize(Decimal("0.01"))


def _opening(company, start, account_ids=None):
    """Balance per account before ``start``: everything for balance-sheet
    accounts, only the current fiscal year for income and expenses."""
    accounts = Account.objects.for_company(company)
    pl_types = [t for t, g in Account.GROUPS.items() if g in ("income", "expense")]
    qs = posted(company).filter(date__lt=start)
    if account_ids is not None:
        qs = qs.filter(account_id__in=account_ids)
    bs = _sums(qs.exclude(account__account_type__in=pl_types))
    pl = _sums(qs.filter(account__account_type__in=pl_types, date__gte=year_start(start)))
    out = {}
    for a in accounts:
        d, c = (bs.get(a.pk) or pl.get(a.pk) or [ZERO, ZERO])
        out[a.pk] = d - c
    return out


def trial_balance(company, start, end):
    """Rows: account, opening, debit, credit, closing (debit positive)."""
    opening = _opening(company, start)
    moves = _sums(posted(company).filter(date__gte=start, date__lte=end))
    rows = []
    for a in Account.objects.for_company(company).order_by("code"):
        op = opening.get(a.pk, ZERO)
        d, c = moves.get(a.pk, [ZERO, ZERO])
        if not (op or d or c):
            continue
        rows.append({"account": a, "opening": op, "debit": d, "credit": c,
                     "closing": op + d - c})
    totals = {k: sum((r[k] for r in rows), ZERO) for k in ("opening", "debit", "credit",
                                                            "closing")}
    return rows, totals


def general_ledger(company, start, end, account=None, partner=None):
    """Per account: opening balance, items with a running balance, closing."""
    qs = posted(company).filter(date__gte=start, date__lte=end).select_related(
        "entry", "partner", "account").order_by("account__code", "date", "entry_id", "id")
    accounts = Account.objects.for_company(company).order_by("code")
    if account is not None:
        qs, accounts = qs.filter(account=account), accounts.filter(pk=account.pk)
    if partner is not None:
        qs = qs.filter(partner=partner)
    opening = _opening(company, start, [a.pk for a in accounts]) if partner is None else {}
    by_acc = OrderedDict((a.pk, {"account": a, "opening": opening.get(a.pk, ZERO),
                                 "items": []}) for a in accounts)
    for it in qs:
        by_acc[it.account_id]["items"].append(it)
    out = []
    for block in by_acc.values():
        if not block["items"] and not block["opening"]:
            continue
        bal = block["opening"]
        rows = []
        for it in block["items"]:
            bal += it.debit - it.credit
            rows.append((it, bal))
        block["rows"], block["closing"] = rows, bal
        block["debit"] = sum((it.debit for it in block["items"]), ZERO)
        block["credit"] = sum((it.credit for it in block["items"]), ZERO)
        out.append(block)
    return out


PL_SECTIONS = [("Revenue", [Account.INCOME]), ("Cost of sales", [Account.COST_OF_SALES]),
               ("Other income", [Account.OTHER_INCOME]),
               ("Operating expenses", [Account.EXPENSE]),
               ("Depreciation", [Account.DEPRECIATION])]


def _pl_amounts(company, start, end):
    """Signed amounts per account: income positive, expenses positive."""
    out = {}
    for r in posted(company).filter(date__gte=start, date__lte=end).values(
            "account_id", "account__account_type").annotate(d=Sum("debit"), c=Sum("credit")):
        grp = Account.GROUPS[r["account__account_type"]]
        if grp == "income":
            out[r["account_id"]] = _q(r["c"]) - _q(r["d"])
        elif grp == "expense":
            out[r["account_id"]] = _q(r["d"]) - _q(r["c"])
    return out


def profit_and_loss(company, start, end, compare=None):
    """Sections with account lines, gross profit and net profit. ``compare``:
    another (start, end) shown side by side."""
    cur = _pl_amounts(company, start, end)
    prev = _pl_amounts(company, *compare) if compare else {}
    accounts = {a.pk: a for a in Account.objects.for_company(company)}
    sections = []
    totals = {}
    for title, types in PL_SECTIONS:
        lines = [(accounts[pk], cur.get(pk, ZERO), prev.get(pk, ZERO))
                 for pk in sorted(set(cur) | set(prev), key=lambda k: accounts[k].code)
                 if accounts[pk].account_type in types]
        t = (sum((ln[1] for ln in lines), ZERO), sum((ln[2] for ln in lines), ZERO))
        totals[title] = t
        sections.append({"title": title, "lines": lines, "total": t[0], "total_prev": t[1]})

    def calc(i):
        gross = totals["Revenue"][i] - totals["Cost of sales"][i]
        net = gross + totals["Other income"][i] - totals["Operating expenses"][i] - \
            totals["Depreciation"][i]
        return gross, net
    (g, n), (gp, np_) = calc(0), calc(1)
    margin = (g * 100 / totals["Revenue"][0]).quantize(Decimal("0.1")) \
        if totals["Revenue"][0] else None
    return {"sections": sections, "gross": g, "net": n, "gross_prev": gp, "net_prev": np_,
            "gross_margin": margin, "compare": bool(compare)}


BS_SECTIONS = [
    ("Assets", [("Bank and cash", [Account.BANK, Account.CASH]),
                ("Receivables", [Account.RECEIVABLE]),
                ("Current assets", [Account.CURRENT_ASSET, Account.PREPAYMENT]),
                ("Fixed assets", [Account.FIXED_ASSET])]),
    ("Liabilities", [("Payables", [Account.PAYABLE]),
                     ("Current liabilities", [Account.CURRENT_LIABILITY]),
                     ("Non-current liabilities", [Account.LONG_LIABILITY])]),
    ("Equity", [("Equity", [Account.EQUITY, Account.EARNINGS])]),
]


def balance_sheet(company, at):
    """Balances at a date. Equity includes this year's result (not yet
    closed) and earlier years' results not moved to an equity account."""
    sums = _sums(posted(company).filter(date__lte=at))
    accounts = Account.objects.for_company(company).order_by("code")
    sections = []
    for title, groups in BS_SECTIONS:
        sign = 1 if title == "Assets" else -1
        subs, total = [], ZERO
        for sub, types in groups:
            lines = []
            for a in accounts:
                if a.account_type not in types or a.pk not in sums:
                    continue
                d, c = sums[a.pk]
                amt = sign * (d - c)
                if amt:
                    lines.append((a, amt))
            st = sum((ln[1] for ln in lines), ZERO)
            subs.append({"title": sub, "lines": lines, "total": st})
            total += st
        sections.append({"title": title, "groups": subs, "total": total})
    this_year = profit_and_loss(company, year_start(at), at)["net"]
    pl_types = [t for t, g in Account.GROUPS.items() if g in ("income", "expense")]
    before = posted(company).filter(date__lt=year_start(at),
                                    account__account_type__in=pl_types).aggregate(
        d=Sum("debit"), c=Sum("credit"))
    retained = _q(before["c"]) - _q(before["d"])
    eq = sections[2]
    extra = [("Retained earnings (earlier years)", retained), ("Result of the year", this_year)]
    eq["groups"].append({"title": "Results", "lines": [(None, v, k) for k, v in extra],
                         "total": retained + this_year})
    eq["total"] += retained + this_year
    assets, liab, equity = sections[0]["total"], sections[1]["total"], sections[2]["total"]
    return {"sections": sections, "assets": assets, "liabilities_equity": liab + equity,
            "difference": assets - liab - equity}


BUCKETS = [("Not due", None, 0), ("1–30", 1, 30), ("31–60", 31, 60), ("61–90", 61, 90),
           ("Over 90", 91, None)]


def aged_balances(company, kind="receivable", at=None):
    """Open receivable or payable items per partner by days past due
    (residual amounts today; ``at`` sets the date overdue days count from)."""
    at = at or timezone.localdate()
    qs = posted(company).filter(account__account_type=kind, reconciled=False).exclude(
        amount_residual=0).select_related("partner", "entry")
    sign = 1 if kind == "receivable" else -1
    partners = defaultdict(lambda: [ZERO] * len(BUCKETS))
    for it in qs:
        due = it.date_maturity or it.date
        days = (at - due).days
        idx = 0
        for i, (_, lo, hi) in enumerate(BUCKETS):
            if lo is None and days <= 0:
                idx = i
                break
            if lo is not None and days >= lo and (hi is None or days <= hi):
                idx = i
                break
        partners[it.partner][idx] += sign * it.amount_residual
    rows = sorted(([p, vals, sum(vals, ZERO)] for p, vals in partners.items()),
                  key=lambda r: -r[2])
    totals = [sum((r[1][i] for r in rows), ZERO) for i in range(len(BUCKETS))]
    return {"buckets": [b[0] for b in BUCKETS], "rows": rows, "totals": totals,
            "total": sum(totals, ZERO)}


def tax_report(company, start, end):
    """Base and tax per tax for the period (posted items), for the VAT return."""
    rows = []
    for t in Tax.objects.for_company(company).order_by("scope", "name"):
        tax_items = posted(company).filter(tax=t, date__gte=start, date__lte=end).aggregate(
            d=Sum("debit"), c=Sum("credit"), b=Sum("tax_base"))
        base_items = posted(company).filter(taxes=t, date__gte=start, date__lte=end).aggregate(
            d=Sum("debit"), c=Sum("credit"))
        sign = -1 if t.scope == Tax.SALE else 1
        base = sign * (_q(base_items["d"]) - _q(base_items["c"]))
        amount = sign * (_q(tax_items["d"]) - _q(tax_items["c"]))
        if base or amount:
            rows.append({"tax": t, "base": base, "amount": amount})
    output = sum((r["amount"] for r in rows if r["tax"].scope == Tax.SALE), ZERO)
    inp = sum((r["amount"] for r in rows if r["tax"].scope != Tax.SALE), ZERO)
    return {"rows": rows, "output": output, "input": inp, "payable": output - inp}

