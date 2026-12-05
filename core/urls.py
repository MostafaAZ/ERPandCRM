from django.urls import include, path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("login/", views.login_view, name="login"),
    path("login/verify/", views.login_verify, name="login_verify"),
    path("logout/", views.logout_view, name="logout"),
    path("language/", views.set_language, name="set_language"),
    path("company/", views.switch_company, name="switch_company"),
    path("search/", views.search, name="search"),
    path("palette/", views.palette, name="palette"),
    path("profile/", views.profile, name="profile"),
    path("reminders/", views.reminders, name="reminders"),
    path("reminders/<int:pk>/", views.reminder_action, name="reminder_action"),
    path("notifications/", views.notifications, name="notifications"),
    path("notifications/<int:pk>/", views.open_notification, name="open_notification"),
    path("settings/users/", views.users, name="users"),
    path("settings/users/new/", views.user_edit, name="user_new"),
    path("settings/users/<int:pk>/", views.user_edit, name="user_edit"),
    path("settings/companies/", include(views.company_crud.urls("companies"))),
    path("settings/rules/", views.rules, name="rules"),
    path("settings/rules/<slug:key>/", views.rule_edit, name="rule_edit"),
    path("settings/reference/", views.reference, name="reference"),
    path("settings/rates/", views.rates, name="rates"),
    path("settings/audit/", views.audit_trail, name="audit"),
] + [
    path(f"settings/reference/{key}/", include(crud.urls(f"ref_{key.replace('-', '_')}")))
    for key, crud in views.REFERENCE.items()
]
