from django.urls import path

from . import views as v

app_name = "reporting"

urlpatterns = [
    path("", v.executive, name="executive"),
    path("stock/", v.stock, name="stock"),
    path("write-offs/", v.writeoffs, name="writeoffs"),
]
