from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.access import role_required
from core.exports import pdf_response
from core.services import audit
from core.tables import Col, Filter, table_view

from . import forms as F_
from . import roles as R
from . import services as S
from .signals import invoice_changed
from .models import (Account, Invoice, Journal, JournalEntry, JournalItem, Payment,
                     PaymentTerm, Tax)

SALE_KINDS = [Invoice.OUT_INVOICE, Invoice.OUT_REFUND]
PURCHASE_KINDS = [Invoice.IN_INVOICE, Invoice.IN_REFUND]


def _err(request, e):
    for m in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, m)


def _co(request, model):
    return model.objects.for_company(request.company)


def _needs_setup(request):
    if S.settings_for(request.company) is None:
        messages.warning(request, "Accounting is not set up yet: install a chart of accounts.")
        return redirect("accounting:settings")
    return None


# ---------------------------------------------------------------------------
# Invoices and bills
# ---------------------------------------------------------------------------
def _invoice_list(request, kinds, title, new_kind):
    qs = _co(request, Invoice).filter(kind__in=kinds).select_related("partner", "currency")
    can_new = request.user.has_role(*R.DRAFT) and S.settings_for(request.company)
    return table_view(request, title, qs, [
        Col("Number", lambda o: str(o), link=lambda o: o.get_absolute_url()),
        Col("Type", "get_kind_display"),
        Col("Partner", "partner.name"), Col("Date", "invoice_date", fmt="date"),
        Col("Due", "due_date", fmt="date"), Col("Reference", "ref"),
        Col("Currency", "currency.code"),
        Col("Total", "amount_total", fmt="money"),
        Col("Amount due", "amount_residual", fmt="money"),
        Col("Total (company)", "amount_total_company", fmt="money", total=True),
        Col("Status", "state", fmt="badge"),
        Col("Payment", "payment_state", fmt="badge"),
    ], filters=[
        Filter("state", "Status", Invoice.STATES),
        Filter("payment_state", "Payment", Invoice.PAYMENT_STATES),
        Filter("overdue", "Overdue", [("1", "Overdue only")], apply=lambda qs, v: qs.filter(
            state=Invoice.POSTED, payment_state__in=[Invoice.NOT_PAID, Invoice.PARTIAL],
            due_date__lt=timezone.localdate())),
        Filter("from", "From", kind="date_from",
               apply=lambda qs, v: qs.filter(invoice_date__gte=v)),
        Filter("to", "To", kind="date_to", apply=lambda qs, v: qs.filter(invoice_date__lte=v)),
    ], search=["name", "ref", "partner__name", "origin"],
        new_url=f"/accounting/invoices/new/{new_kind}/" if can_new else None,
        new_label="New " + dict(Invoice.KINDS)[new_kind].lower())


@role_required(*R.VIEW, "sales_manager")
def invoices(request):
    return _invoice_list(request, SALE_KINDS, "Customer invoices", Invoice.OUT_INVOICE)


@role_required(*R.VIEW, "procurement")
def bills(request):
    return _invoice_list(request, PURCHASE_KINDS, "Vendor bills", Invoice.IN_INVOICE)


def _save_lines(request, inv, lines):
    for f in lines.forms:
        if not f.has_changed() and not f.instance.pk:
            continue
        if f.cleaned_data.get("DELETE"):
            if f.instance.pk:
                f.instance.delete()
            continue
        if not f.cleaned_data.get("product") and not f.cleaned_data.get("description"):
            continue
        line = f.save(commit=False)
        line.invoice = inv
        if not line.description and line.product:
            line.description = line.product.name
        if line.account_id is None:
            line.account = S.default_line_account(inv.company, inv.kind, line.product)
        line.save()
        f.save_m2m()
    S.compute_invoice(inv)


@role_required(*R.DRAFT)
def invoice_edit(request, kind=None, pk=None):
    redirect_setup = _needs_setup(request)
    if redirect_setup:
        return redirect_setup
    inv = get_object_or_404(_co(request, Invoice), pk=pk) if pk else None
    if inv and inv.state != Invoice.DRAFT:
        return redirect(inv.get_absolute_url())
    kind = inv.kind if inv else kind
    if kind not in dict(Invoice.KINDS):
        raise Http404
    scope = Tax.SALE if kind in SALE_KINDS else Tax.PURCHASE
    data = request.POST if request.method == "POST" else None
    form = F_.InvoiceForm(data, instance=inv, company=request.company, kind=kind,
                          initial={"currency": request.company.currency})
    lines = F_.InvoiceLineFormSet(data, instance=inv or Invoice(), prefix="ln",
                                  form_kwargs={"company": request.company, "scope": scope})
    if data and form.is_valid() and lines.is_valid():
        obj = form.save(commit=False)
        if inv is None:
            obj.company, obj.kind, obj.created_by = request.company, kind, request.user
            obj.journal = S.default_journal(request.company, kind)
        obj.save()
        _save_lines(request, obj, lines)
        invoice_changed.send(sender=Invoice, invoice=obj)
        audit(request.user, "update" if inv else "create", f"Saved draft {obj}",
              f"INV-{obj.pk}", request=request)
        return redirect(obj.get_absolute_url())
    return render(request, "core/form.html", {
        "title": f"Edit {inv}" if inv else f"New {dict(Invoice.KINDS)[kind].lower()}",
        "form": form, "formsets": [{"title": "Lines", "formset": lines}],
        "back": "/accounting/invoices/" if kind in SALE_KINDS else "/accounting/bills/"})


@role_required(*R.VIEW, "procurement", "sales_manager")
def invoice_detail(request, pk):
    inv = get_object_or_404(_co(request, Invoice).select_related("partner", "currency",
                                                                 "payment_term", "entry"), pk=pk)
    u = request.user
    pay_form = None
    if inv.state == Invoice.POSTED and inv.amount_residual > 0 and u.has_role(*R.POST):
        pay_form = F_.PaymentForm(request.POST if request.POST.get("action") == "pay" else None,
                                  company=request.company,
                                  initial={"amount": inv.amount_residual,
                                           "date": timezone.localdate()})
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "post" and u.has_role(*R.POST):
                S.post_invoice(u, inv)
                messages.success(request, f"{inv.get_kind_display()} validated.")
            elif action == "cancel" and u.has_role(*R.DRAFT):
                S.cancel_invoice(u, inv)
            elif action == "credit" and u.has_role(*R.POST):
                cn = S.create_credit_note(u, inv, reason=request.POST.get("reason", ""))
                return redirect(cn.get_absolute_url())
            elif action == "pay" and pay_form is not None and pay_form.is_valid():
                d = pay_form.cleaned_data
                S.register_payment(u, [inv], d["journal"], amount=d["amount"], date=d["date"],
                                   ref=d["ref"], method=d["method"])
                messages.success(request, "Payment recorded.")
            return redirect(inv.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    lines = inv.lines.select_related("product", "account").prefetch_related("taxes")
    return render(request, "accounting/invoice.html", {
        "inv": inv, "lines": lines, "taxes": inv.tax_totals(), "pay_form": pay_form,
        "can_post": u.has_role(*R.POST), "can_edit": u.has_role(*R.DRAFT),
        "payments": inv.payments.filter(state=Payment.POSTED),
        "credit_notes": inv.credit_notes.all()})


@role_required(*R.VIEW, "procurement", "sales_manager", "sales")
def invoice_pdf(request, pk):
    inv = get_object_or_404(_co(request, Invoice).select_related("partner", "currency"), pk=pk)
    cur = inv.currency
    rows = []
    for ln in inv.lines.select_related("product").prefetch_related("taxes"):
        rows.append([ln.product.sku if ln.product else "", ln.description, ln.lot_info,
                     ln.quantity, ln.price_unit, f"{ln.discount:g}%" if ln.discount else "",
                     ", ".join(t.name for t in ln.taxes.all()), ln.subtotal])
    p = inv.partner
    paras = [f"{inv.get_kind_display()} {inv}",
             f"Date: {inv.invoice_date:%d %b %Y}" if inv.invoice_date else "Draft",
             f"{'Customer' if inv.is_sale else 'Vendor'}: {p}"
             + (f", tax ID {p.tax_id}" if p.tax_id else ""),
             f"Due: {inv.due_date:%d %b %Y}" if inv.due_date else ""]
    if inv.payment_term:
        paras.append(f"Payment terms: {inv.payment_term.note or inv.payment_term}")
    if inv.ref:
        paras.append(f"Reference: {inv.ref}")
    if request.company.tax_id:
        paras.append(f"Issued by {request.company.legal_name or request.company}, tax ID "
                     f"{request.company.tax_id}")
    for tax, base, amount in inv.tax_totals():
        paras.append(f"{tax.name}: {amount:,.2f} {cur} on {base:,.2f}")
    paras.append(f"Untaxed {inv.amount_untaxed:,.2f} · Taxes {inv.amount_tax:,.2f} · "
                 f"Total {inv.amount_total:,.2f} {cur}")
    if inv.narration:
        paras.append(inv.narration)
    return pdf_response(f"{str(inv).replace('/', '-')}.pdf", inv.get_kind_display(), [{
        "title": "Lines", "headers": ["Code", "Description", "Lots / expiry", "Quantity",
                                      "Unit price", "Discount", "Taxes", f"Amount ({cur})"],
        "rows": rows}], request, paragraphs=[x for x in paras if x], landscape=True,
        inline=True)


# ---------------------------------------------------------------------------
# Payments
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def payments(request):
    qs = _co(request, Payment).select_related("partner", "currency", "journal")
    return table_view(request, "Payments", qs, [
        Col("Number", lambda o: str(o), link=lambda o: o.get_absolute_url()),
        Col("Date", "date", fmt="date"), Col("Type", "get_kind_display"),
        Col("Partner", "partner.name"), Col("Journal", "journal.name"),
        Col("Method", "get_method_display"), Col("Reference", "ref"),
        Col("Amount", "amount", fmt="money"), Col("Currency", "currency.code"),
        Col("Status", "state", fmt="badge"),
    ], filters=[Filter("kind", "Type", Payment.KINDS), Filter("state", "Status", Payment.STATES)],
        search=["name", "ref", "partner__name"],
        new_url="/accounting/payments/new/" if request.user.has_role(*R.POST) else None,
        new_label="New payment")


@role_required(*R.POST)
def payment_new(request):
    redirect_setup = _needs_setup(request)
    if redirect_setup:
        return redirect_setup
    form = F_.NewPaymentForm(request.POST or None, company=request.company,
                             initial={"date": timezone.localdate(),
                                      "currency": request.company.currency})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            p = S.create_payment(request.user, request.company, d["kind"], d["partner"],
                                 d["amount"], d["journal"], currency=d["currency"],
                                 date=d["date"], ref=d["ref"], method=d["method"])
            S.reconcile_items(request.user, list(S.open_items(
                request.company, d["partner"], "receivable" if d["kind"] == "inbound"
                else "payable").filter(currency=d["currency"])))
            return redirect(p.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": "New payment", "form": form, "back": "/accounting/payments/",
        "intro": "A payment without invoices is matched with the partner's oldest open "
                 "invoices in the same currency."})


@role_required(*R.VIEW)
def payment_detail(request, pk):
    p = get_object_or_404(_co(request, Payment).select_related("partner", "entry"), pk=pk)
    return render(request, "accounting/payment.html", {"p": p, "invoices": p.invoices.all()})


# ---------------------------------------------------------------------------
# Journal entries
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def entries(request):
    qs = _co(request, JournalEntry).select_related("journal").annotate(
        amount=Sum("items__debit"))
    return table_view(request, "Journal entries", qs, [
        Col("Number", lambda o: str(o), link=lambda o: o.get_absolute_url()),
        Col("Date", "date", fmt="date"), Col("Journal", "journal.name"),
        Col("Type", "get_kind_display"), Col("Reference", "ref"),
        Col("Amount", "amount", fmt="money"), Col("Status", "state", fmt="badge"),
    ], filters=[
        Filter("journal", "Journal", [(j.pk, j.name) for j in _co(request, Journal)]),
        Filter("kind", "Type", JournalEntry.KINDS), Filter("state", "Status", JournalEntry.STATES),
        Filter("from", "From", kind="date_from", apply=lambda qs, v: qs.filter(date__gte=v)),
        Filter("to", "To", kind="date_to", apply=lambda qs, v: qs.filter(date__lte=v)),
    ], search=["name", "ref"],
        new_url="/accounting/entries/new/" if request.user.has_role(*R.POST) else None,
        new_label="New journal entry")


@role_required(*R.POST)
def entry_new(request):
    redirect_setup = _needs_setup(request)
    if redirect_setup:
        return redirect_setup
    form = F_.EntryForm(request.POST or None, company=request.company,
                        initial={"date": timezone.localdate()})
    lines = F_.EntryLineFormSet(request.POST or None, prefix="ln",
                                form_kwargs={"company": request.company})
    if request.method == "POST" and form.is_valid() and lines.is_valid():
        items = [{"account": f.cleaned_data["account"], "partner": f.cleaned_data["partner"],
                  "label": f.cleaned_data["label"],
                  "debit": f.cleaned_data.get("debit") or 0,
                  "credit": f.cleaned_data.get("credit") or 0}
                 for f in lines if f.cleaned_data.get("account")]
        d = form.cleaned_data
        try:
            e = S.create_entry(request.company, d["journal"], d["date"], items, ref=d["ref"],
                               narration=d["narration"], user=request.user, post=False)
            audit(request.user, "create", f"Created draft entry {e.pk}", f"JE-{e.pk}",
                  request=request)
            return redirect(e.get_absolute_url())
        except ValidationError as e:
            _err(request, e)
    return render(request, "core/form.html", {
        "title": "New journal entry", "form": form,
        "formsets": [{"title": "Lines", "formset": lines}], "back": "/accounting/entries/"})


@role_required(*R.VIEW)
def entry_detail(request, pk):
    e = get_object_or_404(_co(request, JournalEntry).select_related("journal"), pk=pk)
    if request.method == "POST" and request.user.has_role(*R.POST):
        try:
            if request.POST.get("action") == "post":
                S.post_entry(request.user, e)
                audit(request.user, "post", f"Posted entry {e}", e.name, request=request)
            elif request.POST.get("action") == "reverse":
                rev = S.reverse_entry(request.user, e)
                return redirect(rev.get_absolute_url())
        except ValidationError as ex:
            _err(request, ex)
        return redirect(e.get_absolute_url())
    return render(request, "accounting/entry.html", {
        "e": e, "items": e.items.select_related("account", "partner", "currency", "tax"),
        "can_post": request.user.has_role(*R.POST)})


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
@role_required(*R.VIEW)
def accounts(request):
    qs = _co(request, Account).annotate(debit=Sum("items__debit"), credit=Sum("items__credit"))
    return table_view(request, "Chart of accounts", qs, [
        Col("Code", "code", link=lambda o: o.get_absolute_url()), Col("Name", "name"),
        Col("Type", "get_account_type_display"), Col("Matching", "reconcile", fmt="bool"),
        Col("Balance", lambda o: (o.debit or 0) - (o.credit or 0), fmt="money"),
        Col("Active", "is_active", fmt="bool"),
    ], filters=[Filter("account_type", "Type", Account.TYPES)], search=["code", "name"],
        new_url="/accounting/accounts/new/" if request.user.has_role(*R.CONFIG) else None,
        new_label="New account", per_page=200)


@role_required(*R.VIEW)
def account_detail(request, pk):
    acc = get_object_or_404(_co(request, Account), pk=pk)
    qs = JournalItem.objects.filter(account=acc, entry__state=JournalEntry.POSTED
                                    ).select_related("entry", "partner")
    return table_view(request, f"{acc}", qs.order_by("-date", "-id"), [
        Col("Date", "date", fmt="date"),
        Col("Entry", "entry.name", link=lambda o: o.entry.get_absolute_url()),
        Col("Partner", "partner.name"), Col("Label", "label"),
        Col("Debit", "debit", fmt="money", total=True),
        Col("Credit", "credit", fmt="money", total=True),
        Col("Matched", "reconciled", fmt="bool"),
    ], filters=[
        Filter("from", "From", kind="date_from", apply=lambda qs, v: qs.filter(date__gte=v)),
        Filter("to", "To", kind="date_to", apply=lambda qs, v: qs.filter(date__lte=v)),
    ], search=["label", "partner__name", "entry__name"],
        new_url=f"/accounting/accounts/{acc.pk}/edit/" if request.user.has_role(*R.CONFIG)
        else None, new_label="Edit account")


def _config_edit(request, model, form_class, pk, back, title, formset=None):
    obj = get_object_or_404(_co(request, model), pk=pk) if pk else None
    kwargs = {} if form_class is F_.AccountForm or form_class is F_.PaymentTermForm \
        else {"company": request.company}
    form = form_class(request.POST or None, instance=obj, **kwargs)
    fs = formset(request.POST or None, instance=obj or model(), prefix="ln") if formset \
        else None
    if request.method == "POST" and form.is_valid() and (fs is None or fs.is_valid()):
        item = form.save(commit=False)
        if obj is None:
            item.company = request.company
        item.save()
        form.save_m2m()
        if fs is not None:
            fs.instance = item
            fs.save()
        audit(request.user, "update" if obj else "create", f"Saved {title.lower()} {item}",
              f"{model.__name__}-{item.pk}", request=request)
        return redirect(back)
    return render(request, "core/form.html", {
        "title": f"Edit {obj}" if obj else f"New {title.lower()}", "form": form, "back": back,
        "formsets": [{"title": "Instalments", "formset": fs}] if fs else []})


@role_required(*R.CONFIG)
def account_edit(request, pk=None):
    return _config_edit(request, Account, F_.AccountForm, pk, "/accounting/accounts/",
                        "Account")


@role_required(*R.VIEW)
def journals(request):
    return table_view(request, "Journals", _co(request, Journal).select_related(
        "default_account", "currency"), [
        Col("Code", "code", link=lambda o: f"/accounting/journals/{o.pk}/"
            if request.user.has_role(*R.CONFIG) else None),
        Col("Name", "name"), Col("Type", "get_kind_display"),
        Col("Account", "default_account"), Col("Currency", "currency.code"),
        Col("Active", "is_active", fmt="bool")],
        new_url="/accounting/journals/new/" if request.user.has_role(*R.CONFIG) else None,
        new_label="New journal")


@role_required(*R.CONFIG)
def journal_edit(request, pk=None):
    return _config_edit(request, Journal, F_.JournalForm, pk, "/accounting/journals/",
                        "Journal")


@role_required(*R.VIEW)
def taxes(request):
    return table_view(request, "Taxes", _co(request, Tax).select_related("account"), [
        Col("Name", "name", link=lambda o: f"/accounting/taxes/{o.pk}/"
            if request.user.has_role(*R.CONFIG) else None),
        Col("Scope", "get_scope_display"), Col("Rate %", "rate", fmt="qty"),
        Col("In price", "price_include", fmt="bool"), Col("Account", "account"),
        Col("Group", "tax_group"), Col("Authority code", "authority_code"),
        Col("Active", "is_active", fmt="bool")],
        new_url="/accounting/taxes/new/" if request.user.has_role(*R.CONFIG) else None,
        new_label="New tax")


@role_required(*R.CONFIG)
def tax_edit(request, pk=None):
    return _config_edit(request, Tax, F_.TaxForm, pk, "/accounting/taxes/", "Tax")


@role_required(*R.VIEW)
def terms(request):
    return table_view(request, "Payment terms", _co(request, PaymentTerm), [
        Col("Name", "name", link=lambda o: f"/accounting/terms/{o.pk}/"
            if request.user.has_role(*R.CONFIG) else None),
        Col("Instalments", lambda o: ", ".join(f"{ln.percent:g}% at {ln.days} days"
                                               for ln in o.lines.all())),
        Col("Note", "note"), Col("Active", "is_active", fmt="bool")],
        new_url="/accounting/terms/new/" if request.user.has_role(*R.CONFIG) else None,
        new_label="New payment term")


@role_required(*R.CONFIG)
def term_edit(request, pk=None):
    return _config_edit(request, PaymentTerm, F_.PaymentTermForm, pk, "/accounting/terms/",
                        "Payment term", formset=F_.PaymentTermLineFormSet)


@role_required(*R.CONFIG)
def settings_view(request):
    s = S.settings_for(request.company)
    if s is None:
        form = F_.ChartForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            S.install_chart(request.company, form.cleaned_data["template"], request.user)
            messages.success(request, "Chart of accounts installed.")
            return redirect("accounting:settings")
        return render(request, "core/form.html", {
            "title": "Set up accounting", "form": form, "back": "/",
            "intro": "Choose a chart of accounts template. It creates the accounts, journals, "
                     "taxes and payment terms, which you can change afterwards."})
    form = F_.SettingsForm(request.POST or None, instance=s, company=request.company)
    if request.method == "POST" and form.is_valid():
        if ("lock_date" in form.changed_data or "tax_lock_date" in form.changed_data) and \
                not request.user.has_role(*R.LOCK):
            messages.error(request, "Only Finance can change the lock dates.")
        else:
            old = f"{s.lock_date} / {s.tax_lock_date}"
            obj = form.save()
            audit(request.user, "update", "Changed accounting settings", "ACCOUNTING",
                  old=old, new=f"{obj.lock_date} / {obj.tax_lock_date}", request=request)
            messages.success(request, "Settings saved.")
            return redirect("accounting:settings")
    return render(request, "core/form.html", {
        "title": "Accounting settings", "form": form, "back": "/accounting/accounts/",
        "intro": "Default accounts used by automatic entries (invoices, bills, stock, "
                 "exchange differences) and the period lock dates."})


__all__ = ["Decimal"]
