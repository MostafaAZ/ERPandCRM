from django.urls import include, path

from . import views

app_name = "products"

urlpatterns = [
    path("", views.product_list, name="list"),
    path("new/", views.product_edit, name="new"),
    path("<int:pk>/", views.product_detail, name="detail"),
    path("<int:pk>/edit/", views.product_edit, name="edit"),
    path("<int:product_pk>/registrations/new/", views.registration_edit,
         name="registration_new"),
    path("<int:product_pk>/registrations/<int:pk>/", views.registration_edit,
         name="registration_edit"),
    path("registrations/", views.registrations, name="registrations"),
    path("categories/", include(views.categories.urls("categories"))),
    path("dosage-forms/", include(views.dosage_forms.urls("dosage_forms"))),
]
