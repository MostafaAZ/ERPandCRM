from django.urls import path

from . import views as v

app_name = "sales"

urlpatterns = [
    path("quotations/", v.quotations, name="quotations"),
    path("orders/", v.orders, name="orders"),
    path("to-approve/", v.to_approve, name="to_approve"),
    path("to-invoice/", v.to_invoice, name="to_invoice"),
    path("orders/new/", v.order_edit, name="order_new"),
    path("orders/<int:pk>/", v.order_detail, name="order"),
    path("orders/<int:pk>/edit/", v.order_edit, name="order_edit"),
    path("orders/<int:pk>/pdf/", v.order_pdf, name="order_pdf"),
    path("pricelists/", v.pricelists, name="pricelists"),
    path("pricelists/new/", v.pricelist_edit, name="pricelist_new"),
    path("pricelists/<int:pk>/", v.pricelist_edit, name="pricelist"),
    path("terms/", v.terms, name="terms"),
    path("terms/new/", v.terms_edit, name="terms_new"),
    path("terms/<int:pk>/", v.terms_edit, name="terms_edit"),
    path("analysis/", v.analysis, name="analysis"),
]
