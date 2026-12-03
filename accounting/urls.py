from django.urls import path

from . import views as v

app_name = "accounting"

urlpatterns = [
    path("invoices/", v.invoices, name="invoices"),
    path("bills/", v.bills, name="bills"),
    path("invoices/new/<slug:kind>/", v.invoice_edit, name="invoice_new"),
    path("invoices/<int:pk>/", v.invoice_detail, name="invoice"),
    path("invoices/<int:pk>/edit/", v.invoice_edit, name="invoice_edit"),
    path("invoices/<int:pk>/pdf/", v.invoice_pdf, name="invoice_pdf"),
    path("payments/", v.payments, name="payments"),
    path("payments/new/", v.payment_new, name="payment_new"),
    path("payments/<int:pk>/", v.payment_detail, name="payment"),
    path("entries/", v.entries, name="entries"),
    path("entries/new/", v.entry_new, name="entry_new"),
    path("entries/<int:pk>/", v.entry_detail, name="entry"),
    path("accounts/", v.accounts, name="accounts"),
    path("accounts/new/", v.account_edit, name="account_new"),
    path("accounts/<int:pk>/", v.account_detail, name="account"),
    path("accounts/<int:pk>/edit/", v.account_edit, name="account_edit"),
    path("journals/", v.journals, name="journals"),
    path("journals/new/", v.journal_edit, name="journal_new"),
    path("journals/<int:pk>/", v.journal_edit, name="journal_edit"),
    path("taxes/", v.taxes, name="taxes"),
    path("taxes/new/", v.tax_edit, name="tax_new"),
    path("taxes/<int:pk>/", v.tax_edit, name="tax_edit"),
    path("terms/", v.terms, name="terms"),
    path("terms/new/", v.term_edit, name="term_new"),
    path("terms/<int:pk>/", v.term_edit, name="term_edit"),
    path("settings/", v.settings_view, name="settings"),
]
