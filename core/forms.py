from django import forms
from django.contrib.auth.password_validation import validate_password

from .models import Company, ExchangeRate, Role, User


class StyledMixin:
    """Bootstrap classes on every widget."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for f in self.fields.values():
            w = f.widget
            if isinstance(w, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
                w.attrs.setdefault("class", "form-check-input")
            elif isinstance(w, forms.Select):
                w.attrs.setdefault("class", "form-select")
            else:
                w.attrs.setdefault("class", "form-control")
            if isinstance(w, forms.DateInput):
                w.input_type = "date"


class StyledForm(StyledMixin, forms.Form):
    pass


class StyledModelForm(StyledMixin, forms.ModelForm):
    pass


class LoginForm(StyledForm):
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput)


class CodeForm(StyledForm):
    code = forms.RegexField(regex=r"^\d{6}$", max_length=6, label="6-digit code",
                            error_messages={"invalid": "Enter the 6 digits from the email."})


class UserForm(StyledModelForm):
    password = forms.CharField(widget=forms.PasswordInput, required=False,
                               help_text="Leave empty to keep the current password.")

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "job_title", "phone", "language",
                  "roles", "companies", "default_company", "regions", "is_active", "is_locked"]
        widgets = {"roles": forms.CheckboxSelectMultiple,
                   "companies": forms.CheckboxSelectMultiple}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["roles"].queryset = Role.objects.all()
        if self.instance.pk is None:
            self.fields["password"].required = True
            self.fields["password"].help_text = ""

    def clean_email(self):
        return self.cleaned_data["email"].lower()

    def clean_password(self):
        pw = self.cleaned_data.get("password")
        if pw:
            validate_password(pw, self.instance)
        return pw

    def clean(self):
        data = super().clean()
        default, companies = data.get("default_company"), data.get("companies")
        if default and companies is not None and default not in companies:
            self.add_error("default_company", "The default company must be one of the "
                                              "user's companies.")
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.username = user.email
        if self.cleaned_data.get("password"):
            user.set_password(self.cleaned_data["password"])
        if not user.is_locked:
            user.failed_login_attempts = 0
        if commit:
            user.save()
            self.save_m2m()
        return user


class ProfileForm(StyledModelForm):
    class Meta:
        model = User
        fields = ["first_name", "last_name", "phone", "language"]


class CompanyForm(StyledModelForm):
    class Meta:
        model = Company
        fields = ["name", "legal_name", "country", "currency", "tax_id",
                  "commercial_register_no", "address", "phone", "email", "logo", "is_active"]


class ExchangeRateForm(StyledModelForm):
    class Meta:
        model = ExchangeRate
        fields = ["currency", "date", "rate"]
        widgets = {"date": forms.DateInput}

    def clean_rate(self):
        rate = self.cleaned_data["rate"]
        if rate <= 0:
            raise forms.ValidationError("The rate must be greater than zero.")
        return rate


class RuleForm(StyledForm):
    value = forms.DecimalField(max_digits=16, decimal_places=4)


def model_form_for(model, fields, widgets=None):
    """A styled ModelForm class for reference-data screens."""
    meta = type("Meta", (), {"model": model, "fields": fields, "widgets": widgets or {}})
    return type(f"{model.__name__}Form", (StyledModelForm,), {"Meta": meta})
