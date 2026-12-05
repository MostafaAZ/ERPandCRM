from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from core import registry
from core.registry import NavItem, ReminderSpec, SearchResult, Task
from core.rules import rule_int

from .views import EDIT_ROLES, VERIFY_ROLES, VIEW_ROLES


def _pending_licences(request):
    from .models import PartnerLicence
    return PartnerLicence.objects.filter(partner__company=request.company,
                                         status=PartnerLicence.PENDING).count()


registry.register_nav("contacts", "Contacts", "bi-people", order=10, items=[
    NavItem("All contacts", "contacts:list", roles=VIEW_ROLES, order=0),
    NavItem("Licences", "contacts:licences", roles=VERIFY_ROLES, badge=_pending_licences,
            order=10),
    NavItem("Business types", "contacts:types", roles=VIEW_ROLES, order=20, group="config"),
    NavItem("Tags", "contacts:tags", roles=VIEW_ROLES, order=30, group="config"),
    NavItem("Licence types", "contacts:licence_types", roles=VIEW_ROLES, order=40, group="config"),
])


@registry.register_search
def search_partners(request, q):
    from .models import Partner

    if not request.user.has_role(*VIEW_ROLES):
        return []
    qs = Partner.objects.for_company(request.company).filter(
        Q(name__icontains=q) | Q(name_ar__icontains=q) | Q(ref__icontains=q) |
        Q(email__icontains=q) | Q(phone__icontains=q) | Q(tax_id__icontains=q))[:20]
    return [SearchResult("Contacts", str(p), f"/contacts/{p.parent_id or p.pk}/",
                         p.email or p.phone) for p in qs]


@registry.register_tasks
def licence_tasks(request):
    if not request.user.has_role(*VERIFY_ROLES):
        return []
    n = _pending_licences(request)
    return [Task(f"{n} licence{'s' if n != 1 else ''} to verify", n, "/contacts/licences/",
                 "bi-patch-check")]


@registry.register_reminders
def licence_reminders(company):
    from .models import PartnerLicence

    days = rule_int("licence_alert_days", company)
    today = timezone.localdate()
    qs = PartnerLicence.objects.filter(
        partner__company=company, status=PartnerLicence.VERIFIED,
        expiry_date__lte=today + timedelta(days=days)).select_related("partner",
                                                                       "licence_type")
    out = []
    for lic in qs:
        left = (lic.expiry_date - today).days
        state = "expired" if left < 0 else f"expires in {left} days"
        out.append(ReminderSpec(
            key=f"licence-{lic.pk}-{lic.expiry_date}", kind="licence",
            roles=list(VERIFY_ROLES) + ["sales"],
            title=f"{lic.licence_type} of {lic.partner} {state}",
            explain=f"Licence {lic.number} ({lic.licence_type}) held by {lic.partner} "
                    f"{state} on {lic.expiry_date:%d %b %Y}.",
            impact="Without a valid licence the customer cannot be sold regulated "
                   "products, so orders will be blocked and revenue delayed.",
            recommendation="Ask the customer for the renewed licence, upload it and verify "
                           "it.",
            basis=f"Licence expiry date and the {days}-day licence alert rule.",
            url=f"/contacts/{lic.partner_id}/", action_label="Open contact",
            priority="high" if left < 0 else "medium"))
    return out
