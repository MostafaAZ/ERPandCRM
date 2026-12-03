from django import forms
from django.forms import formset_factory

from contacts.models import Partner
from core.forms import StyledForm, StyledModelForm
from core.models import ReasonCode, User
from products.models import Product, ProductCategory

from .models import (LandedCost, LandedCostLine, Location, Lot, NearExpiryOffer, Picking,
                     QualityCheck, Scrap, StockCount, Warehouse)

DATE = forms.DateInput


def _company_products(company):
    return Product.objects.for_company(company).filter(product_type=Product.GOODS,
                                                       is_active=True)


class WarehouseForm(StyledModelForm):
    frozen = forms.BooleanField(required=False, label="Add a freezer (−20 °C) location")

    class Meta:
        model = Warehouse
        fields = ["name", "code", "address", "region", "is_active"]


class LocationForm(StyledModelForm):
    class Meta:
        model = Location
        fields = ["name", "warehouse", "parent", "usage", "storage", "is_quarantine", "capacity",
                  "barcode", "is_active"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = Warehouse.objects.for_company(company)
        self.fields["parent"].queryset = Location.objects.for_company(company).filter(
            usage=Location.VIEW)


class PickingForm(StyledModelForm):
    class Meta:
        model = Picking
        fields = ["warehouse", "partner", "location_src", "location_dest", "scheduled_date",
                  "origin", "note"]
        widgets = {"scheduled_date": DATE, "note": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company=None, kind=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = Warehouse.objects.for_company(company).filter(
            is_active=True)
        self.fields["partner"].queryset = Partner.objects.for_company(company).filter(
            is_active=True, parent=None)
        locs = Location.objects.for_company(company).filter(is_active=True)
        self.fields["location_src"].queryset = locs
        self.fields["location_dest"].queryset = locs
        if kind != Picking.INTERNAL:
            for f in ("location_src", "location_dest"):
                self.fields[f].required = False
                self.fields[f].help_text = "Leave empty for the warehouse default"
        if kind == Picking.INTERNAL:
            del self.fields["partner"]


class MoveLineForm(StyledForm):
    product = forms.ModelChoiceField(queryset=Product.objects.none())
    quantity = forms.DecimalField(min_value=0, max_digits=16, decimal_places=4)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = _company_products(company)


MoveFormSet = formset_factory(MoveLineForm, extra=3, min_num=1, validate_min=True)


class ReceiptLotForm(StyledForm):
    move = forms.TypedChoiceField(coerce=int, label="Product")
    lot_name = forms.CharField(max_length=60, required=False, label="Lot number")
    manufacture_date = forms.DateField(required=False, widget=DATE)
    expiry_date = forms.DateField(required=False, widget=DATE)
    quantity = forms.DecimalField(min_value=0, max_digits=16, decimal_places=4, required=False)

    def __init__(self, *args, moves=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["move"].choices = [(m.pk, m.product.name) for m in moves]


ReceiptLotFormSet = formset_factory(ReceiptLotForm, extra=0)


class InspectForm(StyledModelForm):
    class Meta:
        model = QualityCheck
        fields = ["approved_qty", "rejected_qty", "reason", "disposition", "storage_ok",
                  "documents_ok", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].queryset = ReasonCode.objects.filter(kind="qa-reject",
                                                                   is_active=True)
        if not self.instance.approved_qty and not self.instance.rejected_qty:
            self.initial["approved_qty"] = self.instance.quantity
            self.initial["rejected_qty"] = 0


class CountForm(StyledModelForm):
    lots = forms.ModelMultipleChoiceField(queryset=Lot.objects.none(), required=False,
                                          help_text="For the 'Selected lots' scope")

    class Meta:
        model = StockCount
        fields = ["count_type", "warehouse", "scope", "location", "category", "scheduled_date",
                  "assigned_to"]
        widgets = {"scheduled_date": DATE}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = Warehouse.objects.for_company(company)
        self.fields["location"].queryset = Location.objects.for_company(company).filter(
            usage__in=[Location.INTERNAL, Location.VIEW])
        self.fields["category"].queryset = ProductCategory.objects.filter(is_active=True)
        self.fields["assigned_to"].queryset = User.objects.filter(
            companies=company, is_active=True, roles__code__in=["warehouse", "inventory"]
        ).distinct()
        self.fields["lots"].queryset = Lot.objects.for_company(company).filter(
            stock__quantity__gt=0).distinct().select_related("product")


class ExtraCountForm(StyledForm):
    product = forms.ModelChoiceField(queryset=Product.objects.none(), required=False)
    location = forms.ModelChoiceField(queryset=Location.objects.none(), required=False)
    lot_name = forms.CharField(max_length=60, required=False, label="Lot")
    expiry_date = forms.DateField(required=False, widget=DATE)
    quantity = forms.DecimalField(min_value=0, required=False)

    def __init__(self, *args, company=None, warehouse=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = _company_products(company)
        self.fields["location"].queryset = Location.objects.for_company(company).filter(
            warehouse=warehouse, usage=Location.INTERNAL)


ExtraCountFormSet = formset_factory(ExtraCountForm, extra=2)


class ScrapForm(StyledModelForm):
    class Meta:
        model = Scrap
        fields = ["product", "lot", "location", "quantity", "reason", "disposal_method", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = _company_products(company)
        self.fields["lot"].queryset = Lot.objects.for_company(company).select_related("product")
        self.fields["location"].queryset = Location.objects.for_company(company).filter(
            usage=Location.INTERNAL)
        self.fields["reason"].queryset = ReasonCode.objects.filter(kind="write-off",
                                                                   is_active=True)


class DisposalForm(StyledForm):
    disposal_date = forms.DateField(widget=DATE)
    disposal_cost = forms.DecimalField(min_value=0, max_digits=14, decimal_places=2)
    certificate_ref = forms.CharField(max_length=80, label="Disposal certificate reference")


class CommentForm(StyledForm):
    comment = forms.CharField(max_length=255, required=False)


class OfferForm(StyledModelForm):
    class Meta:
        model = NearExpiryOffer
        fields = ["customer", "quantity", "unit_price", "outcome", "note"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = Partner.objects.for_company(company).filter(
            is_customer=True, parent=None, is_active=True)


class RecallForm(StyledForm):
    product = forms.ModelChoiceField(queryset=Product.objects.none())
    lots = forms.ModelMultipleChoiceField(queryset=Lot.objects.none(),
                                          widget=forms.CheckboxSelectMultiple)
    source = forms.ChoiceField(choices=[("manufacturer", "Manufacturer"),
                                        ("authority", "Regulatory authority"),
                                        ("internal", "Internal QA")])
    authority_ref = forms.CharField(max_length=80, required=False,
                                    label="Authority / manufacturer reference")
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, company=None, product=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = _company_products(company)
        lots = Lot.objects.for_company(company)
        self.fields["lots"].queryset = lots.filter(product=product) if product else lots


class LandedCostForm(StyledModelForm):
    class Meta:
        model = LandedCost
        fields = ["date", "pickings", "split_method", "vendor", "reference"]
        widgets = {"date": DATE, "pickings": forms.CheckboxSelectMultiple}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["pickings"].queryset = Picking.objects.for_company(company).filter(
            kind=Picking.RECEIPT, state=Picking.DONE).order_by("-done_at")[:100]
        self.fields["pickings"].queryset = Picking.objects.filter(
            pk__in=[p.pk for p in self.fields["pickings"].queryset])
        self.fields["vendor"].queryset = Partner.objects.for_company(company).filter(
            is_vendor=True, parent=None)


LandedCostLineFormSet = forms.inlineformset_factory(
    LandedCost, LandedCostLine, form=type("LCLineForm", (StyledModelForm,), {
        "Meta": type("Meta", (), {"model": LandedCostLine,
                                  "fields": ["cost_type", "description", "amount"]})}),
    extra=3, can_delete=True)
