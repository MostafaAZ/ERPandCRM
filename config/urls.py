"""Root URLs. One line per app so branches can add theirs without conflicts."""
from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

urlpatterns = [
    path("", include("core.urls")),
    path("contacts/", include("contacts.urls")),
    path("products/", include("products.urls")),
    # ERP app URLs go below this line
    path("inventory/", include("inventory.urls")),
    path("accounting/", include("accounting.urls")),
    path("purchase/", include("purchase.urls")),
    path("planning/", include("planning.urls")),
    path("sales/", include("sales.urls")),
    path("reporting/", include("reporting.urls")),
    # CRM app URLs go below this line
    path("crm/", include("crm.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
