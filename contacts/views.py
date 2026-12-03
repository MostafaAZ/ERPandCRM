from datetime import timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import role_required
from core.crud import Crud
from core.forms import model_form_for
from core.models import Region
from core.services import audit

from .forms import ChildForm, LicenceForm, PartnerForm
from .models import LicenceType, Partner, PartnerLicence, PartnerTag, PartnerType

# Who may see and edit contacts. Apps may widen this by registering roles
# that hold these codes.
VIEW_ROLES = ("admin", "management", "gm", "finance", "accountant", "sales_manager", "sales",
              "procurement", "warehouse", "inventory", "qa", "regulatory")
EDIT_ROLES = ("admin", "finance", "sales_manager", "sales", "procurement", "regulatory")
VERIFY_ROLES = ("regulatory", "admin")


def partners_for(request):
    return Partner.objects.for_company(request.company)


@role_required(*VIEW_ROLES)
def partner_list(request):
    qs = partners_for(request).filter(parent__isnull=True).select_related(
        "partner_type", "region", "salesperson")
    q = request.GET.get("q", "").strip()
    kind = request.GET.get("kind", "")
    ptype = request.GET.get("type", "")
    region = request.GET.get("region", "")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(name_ar__icontains=q) | Q(ref__icontains=q) |
                       Q(email__icontains=q) | Q(phone__icontains=q) |
                       Q(commercial_register_no__icontains=q) | Q(tax_id__icontains=q))
    if kind == "customers":
        qs = qs.filter(is_customer=True)
    elif kind == "vendors":
        qs = qs.filter(is_vendor=True)
    if ptype:
        qs = qs.filter(partner_type_id=ptype)
    if region:
        qs = qs.filter(region_id=region)
    if request.GET.get("inactive") != "1":
        qs = qs.filter(is_active=True)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "contacts/list.html", {
        "page_obj": page, "q": q, "kind": kind, "ptype": ptype, "region": region,
        "types": PartnerType.objects.filter(is_active=True),
        "regions": Region.objects.filter(is_active=True, country=request.company.country),
        "can_edit": request.user.has_role(*EDIT_ROLES)})


@role_required(*VIEW_ROLES)
def partner_detail(request, pk):
    p = get_object_or_404(partners_for(request).select_related(
        "partner_type", "region", "country", "salesperson", "parent"), pk=pk)
    return render(request, "contacts/detail.html", {
        "p": p, "children": p.children.all(),
        "licences": p.licences.select_related("licence_type", "verified_by"),
        "missing": p.missing_licences_to_buy() if p.is_customer and p.is_company else [],
        "can_edit": request.user.has_role(*EDIT_ROLES),
        "can_verify": request.user.has_role(*VERIFY_ROLES)})


@role_required(*EDIT_ROLES)
def partner_edit(request, pk=None):
    obj = get_object_or_404(partners_for(request), pk=pk) if pk else None
    form = PartnerForm(request.POST or None, instance=obj, company=request.company)
    if request.method == "POST" and form.is_valid():
        p = form.save(commit=False)
        if obj is None:
            p.company = request.company
            if not p.country_id:
                p.country = request.company.country
        p.save()
        form.save_m2m()
        audit(request.user, "create" if obj is None else "update",
              f"{'Created' if obj is None else 'Updated'} contact {p}", f"PARTNER-{p.pk}",
              request=request)
        messages.success(request, "Contact saved.")
        return redirect("contacts:detail", pk=p.pk)
    return render(request, "core/form.html", {
        "title": f"Edit {obj}" if obj else "New contact", "form": form,
        "back": f"/contacts/{obj.pk}/" if obj else "/contacts/"})


@role_required(*EDIT_ROLES)
def child_edit(request, parent_pk, pk=None):
    parent = get_object_or_404(partners_for(request), pk=parent_pk)
    obj = get_object_or_404(parent.children, pk=pk) if pk else None
    form = ChildForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        c = form.save(commit=False)
        c.company, c.parent = request.company, parent
        c.is_company = False
        c.is_customer, c.is_vendor = parent.is_customer, parent.is_vendor
        c.save()
        audit(request.user, "update", f"Saved {c.get_address_type_display().lower()} {c.name} "
                                      f"for {parent}", f"PARTNER-{parent.pk}", request=request)
        messages.success(request, "Saved.")
        return redirect("contacts:detail", pk=parent.pk)
    return render(request, "core/form.html", {
        "title": f"{'Edit' if obj else 'Add'} contact or address for {parent}", "form": form,
        "back": f"/contacts/{parent.pk}/"})


@role_required(*EDIT_ROLES)
def licence_edit(request, partner_pk, pk=None):
    partner = get_object_or_404(partners_for(request), pk=partner_pk)
    obj = get_object_or_404(partner.licences, pk=pk) if pk else None
    form = LicenceForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        lic = form.save(commit=False)
        lic.partner = partner
        if obj is not None and form.changed_data:
            # Any change needs a fresh verification.
            lic.status, lic.verified_by, lic.verified_at = PartnerLicence.PENDING, None, None
        lic.save()
        audit(request.user, "update", f"Saved licence {lic} for {partner}",
              f"PARTNER-{partner.pk}", request=request)
        messages.success(request, "Licence saved. It must be verified by Regulatory Affairs.")
        return redirect("contacts:detail", pk=partner.pk)
    return render(request, "core/form.html", {
        "title": f"{'Edit' if obj else 'Add'} licence for {partner}", "form": form,
        "back": f"/contacts/{partner.pk}/", "multipart": True})


@role_required(*VERIFY_ROLES)
@require_POST
def licence_verify(request, pk):
    lic = get_object_or_404(PartnerLicence, pk=pk, partner__company=request.company)
    decision = request.POST.get("decision")
    if decision not in (PartnerLicence.VERIFIED, PartnerLicence.REJECTED):
        return redirect("contacts:detail", pk=lic.partner_id)
    old = lic.status
    lic.status = decision
    lic.verified_by, lic.verified_at = request.user, timezone.now()
    lic.save()
    audit(request.user, "verification", f"Licence {lic} {lic.get_status_display().lower()}",
          f"PARTNER-{lic.partner_id}", old=old, new=decision, request=request)
    messages.success(request, f"Licence {lic.get_status_display().lower()}.")
    return redirect("contacts:detail", pk=lic.partner_id)


@role_required(*VERIFY_ROLES)
def licences(request):
    """All licences to verify or about to expire."""
    from core.rules import rule_int

    days = rule_int("licence_alert_days", request.company)
    soon = timezone.localdate() + timedelta(days=days)
    qs = PartnerLicence.objects.filter(partner__company=request.company).select_related(
        "partner", "licence_type")
    return render(request, "contacts/licences.html", {
        "pending": qs.filter(status=PartnerLicence.PENDING),
        "expiring": qs.filter(status=PartnerLicence.VERIFIED, expiry_date__lte=soon),
        "days": days})


partner_types = Crud(PartnerType, model_form_for(PartnerType, ["code", "name", "name_ar",
                                                               "is_active"]),
                     title="Business types", columns=[("Name", "name"), ("Code", "code")],
                     search=["name"], view_roles=VIEW_ROLES, base="/contacts/types/")
tags = Crud(PartnerTag, model_form_for(PartnerTag, ["name", "color"]), title="Contact tags",
            columns=[("Name", "name"), ("Colour", "color")], search=["name"],
            view_roles=VIEW_ROLES, edit_roles=("admin", "sales_manager"),
            base="/contacts/tags/")
licence_types = Crud(LicenceType, model_form_for(LicenceType, [
    "name", "authority", "required_to_buy", "has_expiry", "is_active"]),
    columns=[("Name", "name"), ("Authority", "authority"),
             ("Required to buy", "required_to_buy")], search=["name"],
    view_roles=VIEW_ROLES, edit_roles=("admin", "regulatory"), base="/contacts/licence-types/")
