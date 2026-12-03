from django.urls import path

from . import views as v

app_name = "planning"

urlpatterns = [
    path("history/", v.history, name="history"),
    path("history/import/", v.import_new, name="import_new"),
    path("history/import/<int:pk>/", v.import_detail, name="import"),
    path("history/template/", v.import_template, name="import_template"),
    path("forecasts/", v.forecasts, name="forecasts"),
    path("forecasts/new/", v.forecast_new, name="forecast_new"),
    path("forecasts/<int:pk>/", v.forecast_detail, name="forecast"),
    path("forecasts/<int:pk>/product/<int:fp>/", v.forecast_product, name="forecast_product"),
    path("accuracy/", v.accuracy, name="accuracy"),
    path("plans/", v.plans, name="plans"),
    path("plans/<int:pk>/", v.plan_detail, name="plan"),
]
