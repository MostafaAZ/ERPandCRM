from django import forms

from contacts.models import Partner
from core.forms import StyledForm, StyledModelForm
from core.models import Currency
from products.models import Product

from .models import (Account, AccountingSettings, Invoice, InvoiceLine, Journal, PaymentTerm,
                     PaymentTermLine, Tax)

DATE = forms.DateInput


class InvoiceForm(StyledModelForm):
    class Meta:
        model = Invoice
        fields = ["partner", "invoice_date", "payment_term", "due_date", "currency", "ref",
                  "origin", "narration"]
        widgets = {"invoice_date": DATE, "due_date": DATE,
                   "narration": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company=None, kind=None, **kwargs):
        super().__init__(*args, **kwargs)
        sale = kind in (Invoice.OUT_INVOICE, Invoice.OUT_REFUND)
        flt = {"is_customer": True} if sale else {"is_vendor": True}
        self.fields["partner"].queryset = Partner.objects.for_company(company).filter(
            parent=None, is_active=True, **flt)
        self.fields["partner"].label = "Customer" if sale else "Vendor"
        self.fields["payment_term"].queryset = PaymentTerm.objects.for_company(company)
        self.fields["currency"].queryset = Currency.objects.filter(is_active=True)
        self.fields["ref"].label = "Customer reference" if sale else "Vendor bill number"
        self.fields["due_date"].help_text = "Used when no payment term is chosen"


class InvoiceLineForm(StyledModelForm):
    class Meta:
        model = InvoiceLine
        fields = ["product", "description", "account", "quantity", "price_unit", "discount",
                  "taxes"]
        widgets = {"taxes": forms.SelectMultiple(attrs={"size": 2})}

    def __init__(self, *args, company=None, scope=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.for_company(company).filter(
            is_active=True)
        self.fields["account"].queryset = Account.objects.for_company(company).filter(
            is_active=True)
        self.fields["account"].required = False
        self.fields["description"].required = False
        self.fields["taxes"].queryset = Tax.objects.for_company(company).filter(
            scope=scope, is_active=True)
        self.fields["taxes"].required = False


InvoiceLineFormSet = forms.inlineformset_factory(Invoice, InvoiceLine, form=InvoiceLineForm,
                                                 extra=2, can_delete=True)


class PaymentForm(StyledForm):
    journal = forms.ModelChoiceField(queryset=Journal.objects.none())
    amount = forms.DecimalField(max_digits=18, decimal_places=2, min_value=0)
    date = forms.DateField(widget=DATE)
    method = forms.ChoiceField(choices=[("transfer", "Bank transfer"), ("cheque", "Cheque"),
                                        ("cash", "Cash"), ("card", "Card"),
                                        ("other", "Other")])
    ref = forms.CharField(max_length=80, required=False, label="Reference")

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["journal"].queryset = Journal.objects.for_company(company).filter(
            kind__in=[Journal.BANK, Journal.CASH], is_active=True)


class NewPaymentForm(PaymentForm):
    kind = forms.ChoiceField(choices=[("inbound", "Receive money"), ("outbound", "Send money")])
    partner = forms.ModelChoiceField(queryset=Partner.objects.none())
    currency = forms.ModelChoiceField(queryset=Currency.objects.filter(is_active=True))

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, company=company, **kwargs)
        self.fields["partner"].queryset = Partner.objects.for_company(company).filter(
            parent=None, is_active=True)


class EntryForm(StyledForm):
    journal = forms.ModelChoiceField(queryset=Journal.objects.none())
    date = forms.DateField(widget=DATE)
    ref = forms.CharField(max_length=120, required=False, label="Reference")
    narration = forms.CharField(widget=forms.Textarea(attrs={"rows": 2}), required=False)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["journal"].queryset = Journal.objects.for_company(company).filter(
            is_active=True)


class EntryLineForm(StyledForm):
    account = forms.ModelChoiceField(queryset=Account.objects.none(), required=False)
    partner = forms.ModelChoiceField(queryset=Partner.objects.none(), required=False)
    label = forms.CharField(max_length=255, required=False)
    debit = forms.DecimalField(max_digits=18, decimal_places=2, min_value=0, required=False)
    credit = forms.DecimalField(max_digits=18, decimal_places=2, min_value=0, required=False)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = Account.objects.for_company(company).filter(
            is_active=True)
        self.fields["partner"].queryset = Partner.objects.for_company(company).filter(
            parent=None)


EntryLineFormSet = forms.formset_factory(EntryLineForm, extra=4)


class AccountForm(StyledModelForm):
    class Meta:
        model = Account
        fields = ["code", "name", "name_ar", "account_type", "reconcile", "currency",
                  "is_active", "note"]


class JournalForm(StyledModelForm):
    class Meta:
        model = Journal
        fields = ["code", "name", "kind", "default_account", "currency",
                  "bank_account_number", "is_active"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["default_account"].queryset = Account.objects.for_company(company).filter(
            account_type__in=[Account.BANK, Account.CASH])


class TaxForm(StyledModelForm):
    class Meta:
        model = Tax
        fields = ["name", "scope", "rate", "price_include", "account", "tax_group",
                  "authority_code", "is_active"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = Account.objects.for_company(company)


class PaymentTermForm(StyledModelForm):
    class Meta:
        model = PaymentTerm
        fields = ["name", "note", "is_active"]


PaymentTermLineFormSet = forms.inlineformset_factory(
    PaymentTerm, PaymentTermLine, form=type("PTLForm", (StyledModelForm,), {
        "Meta": type("Meta", (), {"model": PaymentTermLine, "fields": ["percent", "days"]})}),
    extra=2, can_delete=True)


class SettingsForm(StyledModelForm):
    class Meta:
        model = AccountingSettings
        exclude = ["company", "chart_template"]
        widgets = {"lock_date": DATE, "tax_lock_date": DATE}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        accounts = Account.objects.for_company(company)
        journals = Journal.objects.for_company(company)
        taxes = Tax.objects.for_company(company)
        for name, f in self.fields.items():
            qs = getattr(f, "queryset", None)
            if qs is None:
                continue
            f.queryset = {Account: accounts, Journal: journals, Tax: taxes}[qs.model]


class ChartForm(StyledForm):
    template = forms.ChoiceField(choices=[("eg", "Egypt (VAT)"), ("generic", "Generic")])
