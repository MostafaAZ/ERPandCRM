from django import forms

from core.forms import StyledModelForm

from .models import Partner, PartnerLicence


class PartnerForm(StyledModelForm):
    class Meta:
        model = Partner
        fields = ["is_company", "name", "name_ar", "ref", "partner_type", "is_customer",
                  "is_vendor", "email", "phone", "mobile", "website", "street", "city",
                  "region", "country", "tax_id", "commercial_register_no", "salesperson",
                  "species", "herd_size", "cold_chain_capable", "tags", "notes", "is_active"]
        widgets = {"species": forms.CheckboxSelectMultiple, "tags": forms.CheckboxSelectMultiple,
                   "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company is not None:
            self.fields["salesperson"].queryset = company.users.filter(is_active=True)


class ChildForm(StyledModelForm):
    """A person or an extra address under a company."""

    class Meta:
        model = Partner
        fields = ["address_type", "name", "job_title", "email", "phone", "mobile", "street",
                  "city", "region", "country", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}


class LicenceForm(StyledModelForm):
    class Meta:
        model = PartnerLicence
        fields = ["licence_type", "number", "issue_date", "expiry_date", "document", "notes"]
        widgets = {"issue_date": forms.DateInput, "expiry_date": forms.DateInput}

    def clean(self):
        data = super().clean()
        lt, exp, iss = data.get("licence_type"), data.get("expiry_date"), data.get("issue_date")
        if lt and lt.has_expiry and not exp:
            self.add_error("expiry_date", "This licence type has an expiry date.")
        if exp and iss and exp < iss:
            self.add_error("expiry_date", "The expiry date is before the issue date.")
        return data
