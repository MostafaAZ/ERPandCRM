from django.urls import path

from . import views as v

app_name = "purchase"

urlpatterns = [
    path("rfqs/", v.rfqs, name="rfqs"),
    path("orders/", v.orders, name="orders"),
    path("to-approve/", v.to_approve, name="to_approve"),
    path("to-bill/", v.to_bill, name="to_bill"),
    path("orders/new/", v.order_edit, name="order_new"),
    path("orders/<int:pk>/", v.order_detail, name="order"),
    path("orders/<int:pk>/edit/", v.order_edit, name="order_edit"),
    path("orders/<int:pk>/pdf/", v.order_pdf, name="order_pdf"),
    path("prices/", v.prices, name="prices"),
    path("prices/new/", v.price_edit, name="price_new"),
    path("prices/<int:pk>/", v.price_edit, name="price_edit"),
    path("vendors/", v.vendors, name="vendors"),
    path("analysis/", v.analysis, name="analysis"),
]
