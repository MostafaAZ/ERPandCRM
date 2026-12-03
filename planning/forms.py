from django import forms

from core.forms import StyledForm
from products.models import ProductCategory


class ImportForm(StyledForm):
    file = forms.FileField(help_text="Excel (.xlsx) or CSV. Columns: product (SKU or name), "
                                     "quantity, and date or month and year. Optional: region, "
                                     "customer, order number, price, total.")


class ForecastForm(StyledForm):
    horizon = forms.IntegerField(label="Months ahead", min_value=1, max_value=24)
    category = forms.ModelChoiceField(ProductCategory.objects.all(), required=False,
                                      help_text="Empty: every stocked product")


class PlanForm(StyledForm):
    period_label = forms.CharField(label="Period", max_length=40, help_text="e.g. 2027-Q1")
