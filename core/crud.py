"""Small list / create / edit screens for master and reference data.

    regions = Crud(Region, RegionForm, base="/settings/reference/regions/",
                   columns=[("Name", "name"), ("Country", "country")],
                   search=["name"], edit_roles=("admin",))
    urlpatterns += regions.urls("regions")   # list, new/, <pk>/

Links are ``base`` (list), ``base + "new/"`` and ``base + "<pk>/"``.
"""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from urllib.parse import urlencode

from .access import role_required
from .services import audit
from .tables import db_path


class Crud:
    def __init__(self, model, form_class, *, title=None, columns=(), search=(),
                 view_roles=(), edit_roles=("admin",), company_scoped=False, base="",
                 ordering=None, per_page=50, detail=False):
        self.model = model
        self.form_class = form_class
        meta = model._meta
        self.title = title or str(meta.verbose_name_plural).capitalize()
        self.singular = str(meta.verbose_name)
        self.columns = columns
        self.search = search
        self.view_roles = view_roles or edit_roles
        self.edit_roles = edit_roles
        self.company_scoped = company_scoped
        self.base = base
        self.detail = detail    # True: rows link to base + pk + "/" as a detail page
        self.ordering = ordering
        self.per_page = per_page

    def queryset(self, request):
        qs = self.model.objects.all()
        if self.company_scoped:
            qs = qs.filter(company=request.company)
        return qs.order_by(*self.ordering) if self.ordering else qs

    # Views --------------------------------------------------------------
    def list_view(self):
        @role_required(*self.view_roles)
        def view(request, **kw):
            qs = self.queryset(request)
            q = request.GET.get("q", "").strip()
            if q and self.search:
                cond = Q()
                for f in self.search:
                    cond |= Q(**{f + "__icontains": q})
                qs = qs.filter(cond)
            sort = request.GET.get("sort", "")
            keys = {db_path(self.model, f): label for label, f in self.columns
                    if isinstance(f, str) and db_path(self.model, f)}
            if sort.lstrip("-") in keys:
                qs = qs.order_by(sort, "pk")
            else:
                sort = ""
            if not qs.ordered:
                qs = qs.order_by("pk")
            page = Paginator(qs, self.per_page).get_page(request.GET.get("page"))
            can_edit = request.user.has_role(*self.edit_roles)
            headers = []
            for label, f in self.columns:
                key = db_path(self.model, f) if isinstance(f, str) else None
                h = {"label": label, "sort": None, "dir": ""}
                if key:
                    h["sort"] = "?" + urlencode({k: v for k, v in (
                        ("q", q), ("sort", f"-{key}" if sort == key else key)) if v})
                    h["dir"] = "asc" if sort == key else "desc" if sort == f"-{key}" else ""
                headers.append(h)
            chips = [{"label": "Search", "value": q, "remove": "?" + (
                f"sort={sort}" if sort else "")}] if q else []
            return render(request, "core/crud_list.html", {
                "title": self.title, "page_obj": page, "columns": self.columns, "q": q,
                "searchable": bool(self.search), "can_edit": can_edit,
                "base": self.base, "headers": headers, "chips": chips, "sort": sort,
                "count": page.paginator.count, "filters": [], "export": False,
                "clear_url": "?", "new_label": f"New {self.singular}",
                "row_url": self.base if (can_edit or self.detail) else "",
            })
        return view

    def form_view(self):
        @role_required(*self.edit_roles)
        def view(request, pk=None):
            obj = get_object_or_404(self.queryset(request), pk=pk) if pk else None
            form = self.form_class(request.POST or None, request.FILES or None, instance=obj)
            if request.method == "POST" and form.is_valid():
                new = obj is None
                item = form.save(commit=False)
                if self.company_scoped and new:
                    item.company = request.company
                item.save()
                form.save_m2m()
                audit(request.user, "create" if new else "update",
                      f"{'Created' if new else 'Updated'} {self.singular} {item}",
                      f"{self.model.__name__}-{item.pk}", request=request)
                messages.success(request, f"{self.singular.capitalize()} saved.")
                return redirect(self.after_save(item, new))
            return render(request, "core/form.html", {
                "title": (f"Edit {self.singular}: {obj}" if obj else f"New {self.singular}"),
                "form": form, "back": self.base, "multipart": True,
                "breadcrumbs": self.breadcrumbs(request)})
        return view

    def breadcrumbs(self, request):
        """Module > this list, so a form shows where it belongs."""
        from .context_processors import active_nav, build_nav

        module, page = active_nav(build_nav(request))
        crumbs = [(module["title"], module["url"])] if module and module["key"] != "home" else []
        label = page["label"] if page and page["url"] == self.base else self.title
        return crumbs + [(label, self.base)]

    def after_save(self, item, new):
        return self.base

    def urls(self, name):
        """URL patterns for the list, new and edit screens, named
        ``name``, ``name_new`` and ``name_edit``."""
        from django.urls import path

        form = self.form_view()
        return [path("", self.list_view(), name=name),
                path("new/", form, name=f"{name}_new"),
                path("<int:pk>/edit/" if self.detail else "<int:pk>/", form,
                     name=f"{name}_edit")]
