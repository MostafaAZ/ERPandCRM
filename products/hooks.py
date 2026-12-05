from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from core import registry
from core.registry import NavItem, ReminderSpec, SearchResult
from core.rules import rule_int

from .views import REGISTRATION_ROLES, VIEW_ROLES

registry.register_nav("products", "Products", "bi-capsule", order=20, items=[
    NavItem("Products", "products:list", roles=VIEW_ROLES, order=0),
    NavItem("Registrations", "products:registrations", roles=REGISTRATION_ROLES, order=10),
    NavItem("Categories", "products:categories", roles=VIEW_ROLES, order=20, group="config"),
    NavItem("Dosage forms", "products:dosage_forms", roles=VIEW_ROLES, order=30, group="config"),
])


@registry.register_search
def search_products(request, q):
    from .models import Product

    if not request.user.has_role(*VIEW_ROLES):
        return []
    qs = Product.objects.for_company(request.company).filter(
        Q(name__icontains=q) | Q(name_ar__icontains=q) | Q(sku__icontains=q) |
        Q(barcode=q))[:20]
    return [SearchResult("Products", str(p), f"/products/{p.pk}/", p.category.name)
            for p in qs]


@registry.register_reminders
def registration_reminders(company):
    from .models import ProductRegistration

    days = rule_int("registration_alert_days", company)
    today = timezone.localdate()
    qs = ProductRegistration.objects.filter(
        product__company=company, product__is_active=True,
        status=ProductRegistration.ACTIVE,
        expiry_date__lte=today + timedelta(days=days)).select_related("product", "country")
    out = []
    for reg in qs:
        left = (reg.expiry_date - today).days
        state = "has expired" if left < 0 else f"expires in {left} days"
        out.append(ReminderSpec(
            key=f"registration-{reg.pk}-{reg.expiry_date}", kind="registration",
            roles=list(REGISTRATION_ROLES),
            title=f"Registration of {reg.product.name} in {reg.country} {state}",
            explain=f"Registration {reg.registration_no} {state} "
                    f"({reg.expiry_date:%d %b %Y}).",
            impact="Once it expires the product can no longer be sold in "
                   f"{reg.country}; stock on hand may have to be written off.",
            recommendation="Start the renewal with the authority and update the "
                           "registration when the new certificate is issued.",
            basis=f"Registration expiry date and the {days}-day registration alert rule.",
            url=f"/products/{reg.product_id}/", action_label="Open product",
            priority="high" if left < 30 else "medium"))
    return out
