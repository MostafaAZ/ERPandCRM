"""Helpers shared by the CRM screens."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core.access import role_required
from core.services import audit

from ..access import MANAGE_ROLES, VIEW_ROLES


def save_audited(request, obj, form, label, new=None):
    new = obj.pk is None if new is None else new
    item = form.save(commit=False)
    if new and hasattr(item, "company_id") and not item.company_id:
        item.company = request.company
    item.save()
    form.save_m2m()
    audit(request.user, "create" if new else "update",
          f"{'Created' if new else 'Updated'} {label} {item}",
          f"{type(item).__name__.upper()}-{item.pk}", request=request)
    return item


class CompanyCrud:
    """List / new / edit screens for company-owned CRM configuration, with
    choice lists limited to the company (``core.crud.Crud`` does not pass the
    company to its forms)."""

    def __init__(self, model, form_class, *, title, columns, base, search=(),
                 view_roles=VIEW_ROLES, edit_roles=MANAGE_ROLES, ordering=None, intro=""):
        self.model, self.form_class, self.title = model, form_class, title
        self.columns, self.base, self.search = columns, base, search
        self.view_roles, self.edit_roles = view_roles, edit_roles
        self.ordering, self.intro = ordering, intro
        self.singular = str(model._meta.verbose_name)

    def queryset(self, request):
        qs = self.model.objects.filter(company=request.company)
        return qs.order_by(*self.ordering) if self.ordering else qs

    def list_view(self):
        @role_required(*self.view_roles)
        def view(request):
            qs = self.queryset(request)
            q = request.GET.get("q", "").strip()
            if q and self.search:
                cond = Q()
                for f in self.search:
                    cond |= Q(**{f + "__icontains": q})
                qs = qs.filter(cond)
            page = Paginator(qs, 50).get_page(request.GET.get("page"))
            return render(request, "crm/crud_list.html", {
                "title": self.title, "page_obj": page, "columns": self.columns, "q": q,
                "searchable": bool(self.search), "intro": self.intro,
                "can_edit": request.user.has_role(*self.edit_roles), "base": self.base})
        return view

    def form_view(self):
        @role_required(*self.edit_roles)
        def view(request, pk=None):
            obj = get_object_or_404(self.queryset(request), pk=pk) if pk else None
            form = self.form_class(request.POST or None, instance=obj, company=request.company)
            if request.method == "POST" and "delete" in request.POST and obj is not None:
                from django.db.models import ProtectedError
                try:
                    obj.delete()
                except ProtectedError:
                    messages.error(request, f"This {self.singular} is in use and cannot be "
                                            "deleted. Deactivate it instead.")
                    return redirect(f"{self.base}{obj.pk}/")
                audit(request.user, "delete", f"Deleted {self.singular} {obj}",
                      f"{self.model.__name__.upper()}-{pk}", request=request)
                messages.success(request, f"{self.singular.capitalize()} deleted.")
                return redirect(self.base)
            if request.method == "POST" and form.is_valid():
                if obj is None:
                    form.instance.company = request.company
                save_audited(request, form.instance, form, self.singular, new=obj is None)
                messages.success(request, f"{self.singular.capitalize()} saved.")
                return redirect(self.base)
            return render(request, "crm/form.html", {
                "title": f"Edit {self.singular}: {obj}" if obj else f"New {self.singular}",
                "form": form, "back": self.base, "can_delete": obj is not None})
        return view

    def urls(self, name):
        from django.urls import path

        form = self.form_view()
        return [path("", self.list_view(), name=name),
                path("new/", form, name=f"{name}_new"),
                path("<int:pk>/", form, name=f"{name}_edit")]


def export_response(request, title, kpis, tables, filters_text="", analysis=None):
    """``?export=pdf`` or ``?export=xlsx`` on a report."""
    from ..exports import to_excel, to_pdf

    fmt = request.GET.get("export")
    if fmt not in ("pdf", "xlsx"):
        return None
    audit(request.user, "export", f"Exported {title} ({fmt.upper()})", "CRM-REPORT",
          request=request)
    from django.http import HttpResponse
    from django.utils.text import slugify

    if fmt == "pdf":
        data = to_pdf(title, filters_text, request.user, request.company, kpis, tables, analysis)
        resp = HttpResponse(data, content_type="application/pdf")
    else:
        data = to_excel(title, filters_text, request.user, request.company, kpis, tables,
                        analysis)
        resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument."
                                               "spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{slugify(title)}.{fmt}"'
    return resp
