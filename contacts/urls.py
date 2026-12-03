from django.urls import include, path

from . import views

app_name = "contacts"

urlpatterns = [
    path("", views.partner_list, name="list"),
    path("new/", views.partner_edit, name="new"),
    path("<int:pk>/", views.partner_detail, name="detail"),
    path("<int:pk>/edit/", views.partner_edit, name="edit"),
    path("<int:parent_pk>/children/new/", views.child_edit, name="child_new"),
    path("<int:parent_pk>/children/<int:pk>/", views.child_edit, name="child_edit"),
    path("<int:partner_pk>/licences/new/", views.licence_edit, name="licence_new"),
    path("<int:partner_pk>/licences/<int:pk>/", views.licence_edit, name="licence_edit"),
    path("licences/<int:pk>/verify/", views.licence_verify, name="licence_verify"),
    path("licences/", views.licences, name="licences"),
    path("types/", include(views.partner_types.urls("types"))),
    path("tags/", include(views.tags.urls("tags"))),
    path("licence-types/", include(views.licence_types.urls("licence_types"))),
]
