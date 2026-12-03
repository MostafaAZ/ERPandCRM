from django import forms

from accounting.models import PaymentTerm, Tax
from contacts.models import Partner
from core.forms import StyledForm, StyledModelForm
from core.models import Currency
from inventory.models import Warehouse
from products.models import Product

from .models import PurchaseLine, PurchaseOrder, VendorPrice

DATE = forms.DateInput


class OrderForm(StyledModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ["vendor", "vendor_ref", "date_order", "currency", "payment_term", "warehouse",
                  "origin", "incoterm", "incoterm_place", "shipping_mode", "country_of_origin",
                  "port_of_entry", "import_permit_no", "import_permit_expiry", "notes"]
        widgets = {"date_order": DATE, "import_permit_expiry": DATE,
                   "notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vendor"].queryset = Partner.objects.for_company(company).filter(
            is_vendor=True, parent=None, is_active=True)
        self.fields["currency"].queryset = Currency.objects.filter(is_active=True)
        self.fields["currency"].required = False
        self.fields["currency"].help_text = "Empty: the vendor's price-list currency"
        self.fields["payment_term"].queryset = PaymentTerm.objects.for_company(company)
        self.fields["warehouse"].queryset = Warehouse.objects.for_company(company).filter(
            is_active=True)


class LineForm(StyledModelForm):
    class Meta:
        model = PurchaseLine
        fields = ["product", "quantity", "price_unit", "discount", "taxes", "date_planned"]
        widgets = {"date_planned": DATE, "taxes": forms.SelectMultiple(attrs={"size": 2})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.for_company(company).filter(
            is_active=True)
        self.fields["taxes"].queryset = Tax.objects.for_company(company).filter(
            scope=Tax.PURCHASE, is_active=True)
        self.fields["taxes"].required = False
        self.fields["price_unit"].required = False
        self.fields["price_unit"].help_text = "Empty: vendor price list"
        self.fields["date_planned"].required = False


LineFormSet = forms.inlineformset_factory(PurchaseOrder, PurchaseLine, form=LineForm, extra=3,
                                          can_delete=True)


class VendorPriceForm(StyledModelForm):
    class Meta:
        model = VendorPrice
        fields = ["vendor", "product", "vendor_code", "price", "currency", "min_qty",
                  "order_multiple", "lead_time_days", "valid_from", "valid_to", "priority",
                  "is_active"]
        widgets = {"valid_from": DATE, "valid_to": DATE}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vendor"].queryset = Partner.objects.for_company(company).filter(
            is_vendor=True, parent=None)
        self.fields["product"].queryset = Product.objects.for_company(company)
        self.fields["currency"].queryset = Currency.objects.filter(is_active=True)


class BillForm(StyledForm):
    ref = forms.CharField(max_length=80, label="Vendor bill number", required=False)
