from django import forms
from django.forms import inlineformset_factory

from core.forms import StyledModelForm

from .models import Product, ProductIngredient, ProductRegistration, ProductSpecies


class ProductForm(StyledModelForm):
    class Meta:
        model = Product
        fields = ["sku", "barcode", "name", "name_ar", "product_type", "category", "uom",
                  "purchase_uom", "pack_size", "list_price", "standard_cost", "tracking",
                  "use_expiry", "shelf_life_days", "min_shelf_life_on_receipt_days",
                  "min_shelf_life_on_sale_days", "storage", "dosage_form", "route",
                  "prescription_only", "controlled", "hazardous", "manufacturer",
                  "country_of_origin", "hs_code", "description", "image", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        if company is not None:
            from contacts.models import Partner
            self.fields["manufacturer"].queryset = Partner.objects.for_company(company).filter(
                is_company=True, is_vendor=True)

    def clean_sku(self):
        sku = self.cleaned_data["sku"].strip()
        qs = Product.objects.filter(company=self.company, sku__iexact=sku)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if self.company is not None and qs.exists():
            raise forms.ValidationError("Another product already uses this reference.")
        return sku


class IngredientForm(StyledModelForm):
    class Meta:
        model = ProductIngredient
        fields = ["substance", "strength"]


class SpeciesForm(StyledModelForm):
    class Meta:
        model = ProductSpecies
        fields = ["species", "dosage", "meat_days", "milk_days", "egg_days"]


IngredientFormSet = inlineformset_factory(Product, ProductIngredient, form=IngredientForm,
                                          extra=2, can_delete=True)
SpeciesFormSet = inlineformset_factory(Product, ProductSpecies, form=SpeciesForm, extra=2,
                                       can_delete=True)


class RegistrationForm(StyledModelForm):
    class Meta:
        model = ProductRegistration
        fields = ["country", "authority", "registration_no", "status", "issue_date",
                  "expiry_date", "certificate"]
        widgets = {"issue_date": forms.DateInput, "expiry_date": forms.DateInput}

    def __init__(self, *args, product=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.product = product

    def clean(self):
        data = super().clean()
        country = data.get("country")
        if country and self.product is not None:
            qs = ProductRegistration.objects.filter(product=self.product, country=country)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error("country", "This product already has a registration for this "
                                          "country.")
        auth = data.get("authority")
        if auth and country and auth.country_id != country.pk:
            self.add_error("authority", "The authority belongs to another country.")
        return data
