from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core.access import role_required
from core.crud import Crud
from core.forms import model_form_for
from core.services import audit

from .forms import IngredientFormSet, ProductForm, RegistrationForm, SpeciesFormSet
from .models import DosageForm, Product, ProductCategory, StorageCondition

VIEW_ROLES = ("admin", "management", "gm", "finance", "accountant", "sales_manager", "sales",
              "procurement", "warehouse", "inventory", "qa", "regulatory")
EDIT_ROLES = ("admin", "procurement", "regulatory", "qa")
REGISTRATION_ROLES = ("admin", "regulatory")


def products_for(request):
    return Product.objects.for_company(request.company)


@role_required(*VIEW_ROLES)
def product_list(request):
    qs = products_for(request).select_related("category", "uom")
    q = request.GET.get("q", "").strip()
    cat = request.GET.get("category", "")
    storage = request.GET.get("storage", "")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(name_ar__icontains=q) | Q(sku__icontains=q) |
                       Q(barcode=q) | Q(ingredients__substance__icontains=q)).distinct()
    if cat:
        qs = qs.filter(Q(category_id=cat) | Q(category__parent_id=cat))
    if storage:
        qs = qs.filter(storage=storage)
    if request.GET.get("inactive") != "1":
        qs = qs.filter(is_active=True)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "products/list.html", {
        "page_obj": page, "q": q, "cat": cat, "storage": storage,
        "categories": ProductCategory.objects.filter(is_active=True),
        "storages": StorageCondition.choices,
        "can_edit": request.user.has_role(*EDIT_ROLES)})


@role_required(*VIEW_ROLES)
def product_detail(request, pk):
    p = get_object_or_404(products_for(request).select_related(
        "category", "uom", "purchase_uom", "dosage_form", "manufacturer"), pk=pk)
    return render(request, "products/detail.html", {
        "p": p, "ingredients": p.ingredients.all(),
        "species": p.target_species.select_related("species"),
        "registrations": p.registrations.select_related("country", "authority"),
        "can_edit": request.user.has_role(*EDIT_ROLES),
        "can_register": request.user.has_role(*REGISTRATION_ROLES)})


@role_required(*EDIT_ROLES)
def product_edit(request, pk=None):
    obj = get_object_or_404(products_for(request), pk=pk) if pk else None
    data, files = (request.POST, request.FILES) if request.method == "POST" else (None, None)
    form = ProductForm(data, files, instance=obj, company=request.company)
    if obj is None:
        form.instance.company = request.company
    ingredients = IngredientFormSet(data, instance=form.instance, prefix="ing")
    species = SpeciesFormSet(data, instance=form.instance, prefix="sp")
    if request.method == "POST" and form.is_valid() and ingredients.is_valid() \
            and species.is_valid():
        with transaction.atomic():
            p = form.save()
            ingredients.instance = species.instance = p
            ingredients.save()
            species.save()
        audit(request.user, "create" if obj is None else "update",
              f"{'Created' if obj is None else 'Updated'} product {p}", f"PRODUCT-{p.pk}",
              request=request)
        messages.success(request, "Product saved.")
        return redirect("products:detail", pk=p.pk)
    return render(request, "core/form.html", {
        "title": f"Edit {obj}" if obj else "New product", "form": form, "multipart": True,
        "formsets": [{"title": "Active ingredients", "formset": ingredients},
                     {"title": "Target species and withdrawal periods", "formset": species}],
        "back": f"/products/{obj.pk}/" if obj else "/products/"})


@role_required(*REGISTRATION_ROLES)
def registration_edit(request, product_pk, pk=None):
    product = get_object_or_404(products_for(request), pk=product_pk)
    obj = get_object_or_404(product.registrations, pk=pk) if pk else None
    form = RegistrationForm(request.POST or None, request.FILES or None, instance=obj,
                            product=product)
    if obj is None and request.method == "GET":
        form.initial.setdefault("country", request.company.country_id)
    if request.method == "POST" and form.is_valid():
        reg = form.save(commit=False)
        old = obj.status if obj else ""
        reg.product, reg.updated_by = product, request.user
        reg.save()
        audit(request.user, "update", f"Saved registration {reg}", f"PRODUCT-{product.pk}",
              old=old, new=reg.status, request=request)
        messages.success(request, "Registration saved.")
        return redirect("products:detail", pk=product.pk)
    return render(request, "core/form.html", {
        "title": f"{'Edit' if obj else 'Add'} registration for {product.name}", "form": form,
        "multipart": True, "back": f"/products/{product.pk}/"})


@role_required(*REGISTRATION_ROLES)
def registrations(request):
    from .models import ProductRegistration

    qs = ProductRegistration.objects.filter(product__company=request.company).select_related(
        "product", "country", "authority").order_by("expiry_date")
    status = request.GET.get("status", "")
    if status:
        qs = qs.filter(status=status)
    return render(request, "products/registrations.html", {
        "items": qs, "status": status, "statuses": ProductRegistration.STATUSES,
        "unregistered": products_for(request).filter(
            is_active=True, category__is_regulated=True).exclude(
            registrations__country=request.company.country)})


categories = Crud(ProductCategory, model_form_for(ProductCategory, [
    "name", "parent", "is_regulated", "is_expiring", "cost_method", "is_active"]),
    columns=[("Name", "__str__"), ("Regulated", "is_regulated"), ("Expiring", "is_expiring"),
             ("Costing", "cost_method")],
    search=["name"], view_roles=VIEW_ROLES, edit_roles=("admin", "procurement", "regulatory"),
    base="/products/categories/")
dosage_forms = Crud(DosageForm, model_form_for(DosageForm, ["name", "name_ar"]),
                    columns=[("Name", "name"), ("Arabic", "name_ar")], search=["name"],
                    view_roles=VIEW_ROLES, edit_roles=("admin", "regulatory"),
                    base="/products/dosage-forms/")
