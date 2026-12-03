from django import forms

from accounting.models import PaymentTerm, Tax
from contacts.models import Partner
from core.forms import StyledModelForm
from core.models import Currency
from inventory.models import Lot, Warehouse
from products.models import Product, ProductCategory

from .models import CustomerTerms, Pricelist, PricelistItem, SaleLine, SaleOrder

DATE = forms.DateInput


class OrderForm(StyledModelForm):
    class Meta:
        model = SaleOrder
        fields = ["customer", "client_order_ref", "date_order", "validity_date",
                  "commitment_date", "pricelist", "currency", "payment_term", "warehouse",
                  "salesperson", "origin", "note"]
        widgets = {"date_order": DATE, "validity_date": DATE, "commitment_date": DATE,
                   "note": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = Partner.objects.for_company(company).filter(
            is_customer=True, parent=None, is_active=True)
        self.fields["pricelist"].queryset = Pricelist.objects.for_company(company).filter(
            is_active=True)
        self.fields["pricelist"].help_text = "Empty: the customer's price list"
        self.fields["currency"].queryset = Currency.objects.filter(is_active=True)
        self.fields["currency"].required = False
        self.fields["currency"].help_text = "Empty: the price list's currency"
        self.fields["payment_term"].queryset = PaymentTerm.objects.for_company(company)
        self.fields["payment_term"].help_text = "Empty: the customer's terms"
        self.fields["warehouse"].queryset = Warehouse.objects.for_company(company).filter(
            is_active=True)
        self.fields["salesperson"].queryset = company.users.filter(is_active=True)
        self.fields["validity_date"].required = False


class LineForm(StyledModelForm):
    class Meta:
        model = SaleLine
        fields = ["product", "lot", "quantity", "price_unit", "discount", "taxes"]
        widgets = {"taxes": forms.SelectMultiple(attrs={"size": 2})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.for_company(company).filter(
            is_active=True)
        self.fields["lot"].queryset = Lot.objects.for_company(company).filter(
            hold=Lot.OK).select_related("product")
        self.fields["lot"].required = False
        self.fields["taxes"].queryset = Tax.objects.for_company(company).filter(
            scope=Tax.SALE, is_active=True)
        self.fields["taxes"].required = False
        self.fields["price_unit"].required = False
        self.fields["price_unit"].help_text = "Empty: price list"

    def clean(self):
        cd = super().clean()
        lot, product = cd.get("lot"), cd.get("product")
        if lot and product and lot.product_id != product.pk:
            self.add_error("lot", "This lot belongs to another product.")
        return cd


LineFormSet = forms.inlineformset_factory(SaleOrder, SaleLine, form=LineForm, extra=3,
                                          can_delete=True)


class PricelistForm(StyledModelForm):
    class Meta:
        model = Pricelist
        fields = ["name", "currency", "is_active", "notes"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"].queryset = Currency.objects.filter(is_active=True)


class ItemForm(StyledModelForm):
    class Meta:
        model = PricelistItem
        fields = ["product", "category", "min_qty", "kind", "value", "valid_from", "valid_to"]
        widgets = {"valid_from": DATE, "valid_to": DATE}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.for_company(company)
        self.fields["category"].queryset = ProductCategory.objects.all()

    def clean(self):
        cd = super().clean()
        if cd.get("product") and cd.get("category"):
            self.add_error("category", "Choose a product or a category, not both.")
        if cd.get("kind") == PricelistItem.DISCOUNT and cd.get("value") is not None and \
                not 0 <= cd["value"] <= 100:
            self.add_error("value", "A discount is between 0 and 100%.")
        return cd


ItemFormSet = forms.inlineformset_factory(Pricelist, PricelistItem, form=ItemForm, extra=3,
                                          can_delete=True)


class TermsForm(StyledModelForm):
    class Meta:
        model = CustomerTerms
        fields = ["partner", "pricelist", "payment_term", "credit_limit", "on_hold",
                  "hold_reason", "min_shelf_life_days", "notes"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        self.fields["partner"].queryset = Partner.objects.for_company(company).filter(
            is_customer=True, parent=None)
        self.fields["partner"].label = "Customer"
        self.fields["pricelist"].queryset = Pricelist.objects.for_company(company)
        self.fields["payment_term"].queryset = PaymentTerm.objects.for_company(company)
        if self.instance.pk:
            self.fields["partner"].disabled = True

    def clean_partner(self):
        p = self.cleaned_data["partner"]
        if CustomerTerms.objects.filter(company=self.company, partner=p).exclude(
                pk=self.instance.pk).exists():
            raise forms.ValidationError("This customer already has terms.")
        return p

    def clean(self):
        cd = super().clean()
        if cd.get("on_hold") and not cd.get("hold_reason"):
            self.add_error("hold_reason", "Say why the customer is on hold.")
        return cd
