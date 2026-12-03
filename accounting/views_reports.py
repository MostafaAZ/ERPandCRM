"""Bank statement screens and financial reports."""
from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from contacts.models import Partner
from core.access import role_required
from core.exports import excel_response, pdf_response
from core.forms import StyledForm
from core.tables import Col, Filter, table_view

from . import bank as B
from . import reports as RP
from . import roles as R
from .models import Account, BankStatement, Invoice, Journal, JournalItem

ZERO = Decimal(0)


def _err(request, e):
    for m in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, m)


def _co(request, model):
    return model.objects.for_company(request.company)


# ---------------------------------------------------------------------------
# Bank statements
# ---------------------------------------------------------------------------
class StatementImportForm(StyledForm):
    journal = forms.ModelChoiceField(Journal.objects.none(), label="Bank or cash journal")
    file = forms.FileField(help_text="CSV or Excel export from the bank: a date column and an "
                                     "amount column (or debit and credit columns); "
                                     "description, reference and payee are optional.")
    name = forms.CharField(max_length=60, required=False, help_text="Empty: journal and date")
    balance_start = forms.DecimalField(required=False, help_text="Empty: last statement's "
                                                                 "closing balance")
    balance_end = forms.DecimalField(required=False, label="Closing balance (from the bank)",
                                     help_text="Empty: opening balance plus the lines")

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["journal"].queryset = Journal.objects.for_company(company).filter(
            kind__in=[Journal.BANK, Journal.CASH])


@role_required(*R.VIEW)
def statements(request):
    return table_view(request, "Bank statements", _co(request, BankStatement).select_related(
        "journal"), [
        Col("Statement", "name", link=lambda o: o.get_absolute_url()),
        Col("Journal", "journal.name"), Col("Date", "date", fmt="date"),
        Col("Opening", "balance_start", fmt="money"), Col("Closing", "balance_end", fmt="money"),
        Col("Lines", lambda o: o.lines.count(), align="end"),
        Col("To match", lambda o: o.lines.filter(is_reconciled=False).count(), align="end"),
    ], filters=[Filter("journal", "Journal", [(j.pk, j.name) for j in _co(request, Journal)
                                               .filter(kind__in=["bank", "cash"])])],
        search=["name", "lines__label", "lines__ref"],
        new_url="/accounting/statements/import/" if request.user.has_role(*R.POST) else None,
        new_label="Import statement")


@role_required(*R.POST)
def statement_import(request):
    form = StatementImportForm(request.POST or None, request.FILES or None,
                               company=request.company)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            st = B.import_statement(request.company, request.user, d["journal"], d["file"],
                                    name=d["name"], balance_start=d["balance_start"],
                                    balance_end=d["balance_end"])
            if st.skipped:
                messages.info(request, f"{st.skipped} line(s) were already imported and were "
                                       f"skipped.")
            return redirect(st.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {"title": "Import bank statement", "form": form,
                                              "multipart": True,
                                              "back": "/accounting/statements/"})


@role_required(*R.VIEW)
def statement_detail(request, pk):
    st = get_object_or_404(_co(request, BankStatement).select_related("journal"), pk=pk)
    can = request.user.has_role(*R.POST)
    if request.method == "POST" and can:
        line = get_object_or_404(st.lines, pk=request.POST.get("line"))
        action = request.POST.get("action")
        try:
            if action == "items":
                items = JournalItem.objects.filter(pk__in=request.POST.getlist("item"),
                                                   company=request.company)
                B.match_items(request.user, line, items)
            elif action == "invoices":
                invs = _co(request, Invoice).filter(pk__in=request.POST.getlist("invoice"))
                B.match_invoices(request.user, line, invs)
            elif action == "writeoff":
                acc = get_object_or_404(_co(request, Account),
                                        pk=request.POST.get("account") or 0)
                partner = _co(request, Partner).filter(pk=request.POST.get("partner") or 0
                                                       ).first()
                B.write_off(request.user, line, acc, request.POST.get("label", "").strip(),
                            partner)
            elif action == "unmatch":
                B.unmatch(request.user, line)
            return redirect(f"{st.get_absolute_url()}#line-{line.pk}")
        except ValidationError as e:
            _err(request, e)
    lines = []
    for ln in st.lines.select_related("partner", "entry"):
        if ln.is_reconciled:
            matched = list(JournalItem.objects.filter(statement_line=ln).select_related("entry"))
            lines.append({"line": ln, "matched": matched})
        else:
            items, invs = B.suggestions(ln)
            lines.append({"line": ln, "items": items, "invoices": invs})
    return render(request, "accounting/statement.html", {
        "st": st, "lines": lines, "can": can, "difference": B.statement_difference(st),
        "outstanding": B.outstanding_items(st.journal)[:50],
        "accounts": _co(request, Account).filter(is_active=True),
        "todo": sum(1 for x in lines if not x["line"].is_reconciled)})


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------
def _period(request, default="year"):
    today = timezone.localdate()
    start = request.GET.get("from") or (date(today.year, 1, 1) if default == "year"
                                        else today.replace(day=1)).isoformat()
    end = request.GET.get("to") or today.isoformat()
    try:
        return date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        return date(today.year, 1, 1), today


def _render(request, title, tables, *, start=None, end=None, at=None, intro="", kpis=(),
            extra_params="", controls=None):
    """Tables: {"title", "headers", "rows": [{"cells", "bold", "link", "indent"}]}."""
    fmt = request.GET.get("export")
    period = f"{start:%d %b %Y} to {end:%d %b %Y}" if start else (
        f"At {at:%d %b %Y}" if at else "")
    if fmt in ("xlsx", "pdf"):
        plain = [{"title": t["title"], "headers": t["headers"],
                  "rows": [r["cells"] for r in t["rows"]]} for t in tables]
        fn = excel_response if fmt == "xlsx" else pdf_response
        name = title.lower().replace(" ", "-").replace("&", "and")
        return fn(f"{name}.{fmt}", title, plain, request, period)
    return render(request, "accounting/report.html", {
        "title": title, "tables": tables, "start": start, "end": end, "at": at,
        "period": period, "intro": intro, "kpis": kpis, "extra_params": extra_params,
        "controls": controls or []})


def _row(cells, bold=False, link=None, indent=0):
    return {"cells": cells, "bold": bold, "link": link, "indent": indent}


@role_required(*R.VIEW)
def reports_index(request):
    return render(request, "accounting/reports.html", {"reports": [
        ("Profit and loss", "/accounting/reports/profit-loss/",
         "Revenue, cost of sales and expenses for a period, with the previous period."),
        ("Balance sheet", "/accounting/reports/balance-sheet/",
         "Assets, liabilities and equity at a date."),
        ("Trial balance", "/accounting/reports/trial-balance/",
         "Opening balance, movements and closing balance of every account."),
        ("General ledger", "/accounting/reports/ledger/",
         "Every posted line per account with a running balance."),
        ("Aged receivables", "/accounting/reports/aged/?kind=receivable",
         "What customers owe, by days past due."),
        ("Aged payables", "/accounting/reports/aged/?kind=payable",
         "What we owe vendors, by days past due."),
        ("Tax report", "/accounting/reports/tax/",
         "Taxable amounts and tax per tax for the VAT return."),
    ]})


@role_required(*R.VIEW)
def trial_balance(request):
    start, end = _period(request)
    rows, tot = RP.trial_balance(request.company, start, end)
    table = [_row([r["account"].code, r["account"].name, r["opening"], r["debit"], r["credit"],
                   r["closing"]], link=f"/accounting/reports/ledger/?account="
                                       f"{r['account'].pk}&from={start}&to={end}")
             for r in rows]
    table.append(_row(["", "Total", tot["opening"], tot["debit"], tot["credit"],
                       tot["closing"]], bold=True))
    return _render(request, "Trial balance", [{
        "title": "Accounts", "headers": ["Code", "Account", "Opening", "Debit", "Credit",
                                         "Closing"], "rows": table}], start=start, end=end,
        intro="Balances are debit positive. Income and expense accounts start the year at zero.")


@role_required(*R.VIEW)
def ledger(request):
    start, end = _period(request, "month")
    account = _co(request, Account).filter(pk=request.GET.get("account") or 0).first()
    partner = _co(request, Partner).filter(pk=request.GET.get("partner") or 0).first()
    blocks = RP.general_ledger(request.company, start, end, account, partner)
    tables = []
    for b in blocks:
        rows = [_row(["", "Opening balance", "", "", "", "", b["opening"]], bold=True)] \
            if partner is None else []
        for it, bal in b["rows"]:
            rows.append(_row([it.date, it.entry.name, it.entry.ref or "",
                              str(it.partner or ""), it.label, it.debit - it.credit, bal],
                             link=it.entry.get_absolute_url()))
        rows.append(_row(["", "Closing balance", "", "", f"Debit {b['debit']:,.2f} · credit "
                                                         f"{b['credit']:,.2f}", "",
                          b["closing"]], bold=True))
        tables.append({"title": str(b["account"]), "headers": [
            "Date", "Entry", "Reference", "Partner", "Label", "Amount", "Balance"],
            "rows": rows})
    params = (f"&account={account.pk}" if account else "") + (
        f"&partner={partner.pk}" if partner else "")
    controls = [{"name": "account", "label": "All accounts", "value": account.pk if account
                 else "", "options": [(a.pk, str(a)) for a in _co(request, Account)]}]
    return _render(request, "General ledger" + (f" – {partner}" if partner else ""), tables,
                   start=start, end=end, extra_params=params, controls=controls,
                   intro="Amounts are debit positive." if tables else
                   "No posted lines in this period.")


@role_required(*R.VIEW)
def profit_loss(request):
    start, end = _period(request)
    days = (end - start).days
    prev = (start - timedelta(days=days + 1), start - timedelta(days=1))
    if start.month == 1 and start.day == 1 and end.month == 12 and end.day == 31:
        prev = (date(start.year - 1, 1, 1), date(end.year - 1, 12, 31))
    pl = RP.profit_and_loss(request.company, start, end, compare=prev)
    rows = []
    for sec in pl["sections"]:
        rows.append(_row([sec["title"], "", ""], bold=True))
        for a, cur, old in sec["lines"]:
            rows.append(_row([f"{a.code} {a.name}", cur, old], indent=1,
                             link=f"/accounting/reports/ledger/?account={a.pk}&from={start}"
                                  f"&to={end}"))
        rows.append(_row([f"Total {sec['title'].lower()}", sec["total"], sec["total_prev"]],
                         bold=True))
        if sec["title"] == "Cost of sales":
            rows.append(_row(["Gross profit", pl["gross"], pl["gross_prev"]], bold=True))
    rows.append(_row(["Net profit", pl["net"], pl["net_prev"]], bold=True))
    kpis = [("Gross profit", pl["gross"]), ("Net profit", pl["net"])]
    if pl["gross_margin"] is not None:
        kpis.append(("Gross margin", f"{pl['gross_margin']}%"))
    return _render(request, "Profit and loss", [{
        "title": "Profit and loss", "headers": [
            "", f"{start:%d %b %Y} – {end:%d %b %Y}",
            f"{prev[0]:%d %b %Y} – {prev[1]:%d %b %Y}"], "rows": rows}],
        start=start, end=end, kpis=kpis)


@role_required(*R.VIEW)
def balance_sheet(request):
    try:
        at = date.fromisoformat(request.GET.get("at") or "")
    except ValueError:
        at = timezone.localdate()
    bs = RP.balance_sheet(request.company, at)
    rows = []
    for sec in bs["sections"]:
        rows.append(_row([sec["title"], ""], bold=True))
        for g in sec["groups"]:
            if not g["lines"]:
                continue
            rows.append(_row([g["title"], ""], bold=True, indent=1))
            for ln in g["lines"]:
                if ln[0] is None:
                    rows.append(_row([ln[2], ln[1]], indent=2))
                else:
                    rows.append(_row([f"{ln[0].code} {ln[0].name}", ln[1]], indent=2,
                                     link=f"/accounting/reports/ledger/?account={ln[0].pk}"
                                          f"&from={at.year}-01-01&to={at}"))
            rows.append(_row([f"Total {g['title'].lower()}", g["total"]], indent=1))
        rows.append(_row([f"Total {sec['title'].lower()}", sec["total"]], bold=True))
    rows.append(_row(["Total liabilities and equity", bs["liabilities_equity"]], bold=True))
    kpis = [("Total assets", bs["assets"]), ("Liabilities and equity",
                                             bs["liabilities_equity"])]
    if bs["difference"]:
        kpis.append(("Difference (check opening balances)", bs["difference"]))
    return _render(request, "Balance sheet", [{"title": "Balance sheet",
                                               "headers": ["", f"{at:%d %b %Y}"],
                                               "rows": rows}], at=at, kpis=kpis)


@role_required(*R.VIEW)
def aged(request):
    kind = "payable" if request.GET.get("kind") == "payable" else "receivable"
    try:
        at = date.fromisoformat(request.GET.get("at") or "")
    except ValueError:
        at = timezone.localdate()
    ag = RP.aged_balances(request.company, kind, at)
    rows = [_row([str(p or "(no partner)")] + vals + [total],
                 link=f"/accounting/reports/ledger/?partner={p.pk}&from=2000-01-01&to={at}"
                 if p else None) for p, vals, total in ag["rows"]]
    rows.append(_row(["Total"] + ag["totals"] + [ag["total"]], bold=True))
    title = "Aged payables" if kind == "payable" else "Aged receivables"
    return _render(request, title, [{"title": title, "headers": ["Partner"] + ag["buckets"]
                                     + ["Total"], "rows": rows}], at=at,
                   extra_params=f"&kind={kind}",
                   intro="Open amounts by days past the due date.")


@role_required(*R.VIEW)
def tax(request):
    start, end = _period(request, "month")
    tr = RP.tax_report(request.company, start, end)
    rows = [_row([r["tax"].name, r["tax"].get_scope_display(), f"{r['tax'].rate:g}%",
                  r["base"], r["amount"]]) for r in tr["rows"]]
    rows += [_row(["Output tax (sales)", "", "", "", tr["output"]], bold=True),
             _row(["Input tax (purchases)", "", "", "", tr["input"]], bold=True),
             _row(["Tax to pay (refund if negative)", "", "", "", tr["payable"]], bold=True)]
    return _render(request, "Tax report", [{"title": "Taxes", "headers": [
        "Tax", "Scope", "Rate", "Taxable amount", "Tax"], "rows": rows}], start=start, end=end,
        intro="From posted entries in the period. Credit notes reduce the amounts.")

