"""List screens with filters, search, totals, paging and Excel/PDF export.

    from core.tables import Col, Filter, table_view

    def lots(request):
        qs = Lot.objects.for_company(request.company)
        return table_view(request, "Lots", qs, [
            Col("Lot", "name", link=lambda o: o.get_absolute_url()),
            Col("Product", "product"),
            Col("Expiry", "expiry_date", fmt="date"),
            Col("On hand", "qty_on_hand", fmt="qty", total=True),
        ], filters=[Filter("state", "State", choices=Lot.STATES)],
           search=["name", "product__name"], new_url="/inventory/lots/new/")

``?export=xlsx`` or ``?export=pdf`` exports every filtered row.

Columns whose value is a database field can be sorted (``?sort=expiry_date``,
``?sort=-expiry_date``); pass ``Col(sort=False)`` to turn it off or
``Col(sort="partner__name")`` to sort on another field. The whole row opens
the first column's link. See docs/DESIGN.md for the list layout.
"""
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Optional

from django.core.exceptions import FieldDoesNotExist
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone
from django.utils.html import format_html

from .status import tone

BADGES = {
    # state -> bootstrap colour; shared by every app's status columns
    "draft": "secondary", "quotation": "secondary", "rfq": "secondary", "new": "info",
    "sent": "info", "waiting": "warning", "to_approve": "warning", "pending": "warning",
    "ready": "primary", "assigned": "primary", "in_progress": "primary", "submitted": "info",
    "confirmed": "primary", "purchase": "primary", "sale": "primary", "posted": "success",
    "done": "success", "approved": "success", "released": "success", "passed": "success",
    "paid": "success", "closed": "dark", "cancelled": "dark", "cancel": "dark",
    "rejected": "danger", "failed": "danger", "expired": "danger", "recalled": "danger",
    "blocked": "danger", "quarantine": "warning", "near_expiry": "warning",
    "partial": "warning", "not_paid": "secondary", "in_payment": "info", "reversed": "dark",
    "returned": "warning", "open": "warning", "disposed": "dark", "high": "danger",
    "medium": "warning", "low": "secondary", "awaiting_approval": "warning", "flagged": "danger",
    "within": "success", "recount": "warning",
}


def resolve(obj, path):
    if callable(path):
        return path(obj)
    for part in path.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part, None)
        if callable(obj) and not hasattr(obj, "all"):
            obj = obj()
    return obj


def fmt_value(value, fmt=None):
    if value is None or value == "":
        return ""
    if fmt == "money":
        return f"{Decimal(value):,.2f}"
    if fmt == "qty":
        d = Decimal(value)
        return f"{int(d):,}" if d == d.to_integral() else f"{d.normalize():,f}"
    if fmt == "pct":
        return f"{Decimal(value):,.1f}%"
    if fmt == "date" or (fmt is None and isinstance(value, date) and not isinstance(value, datetime)):
        return f"{value:%d %b %Y}"
    if fmt == "datetime" or isinstance(value, datetime):
        return f"{timezone.localtime(value) if timezone.is_aware(value) else value:%d %b %Y %H:%M}"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


@dataclass
class Col:
    label: str
    value: Any                        # attribute path ("product.name") or fn(obj)
    fmt: Optional[str] = None         # money, qty, pct, date, datetime, badge, bool
    link: Optional[Callable] = None   # fn(obj) -> url
    total: bool = False
    align: str = ""                   # "end" for numbers (automatic for money/qty)
    badge_value: Any = None           # for fmt="badge": path to the state code
    export: bool = True
    sort: Any = None                  # None: automatic for fields, False: off, or a field
    nowrap: Optional[bool] = None     # None: automatic for dates, numbers and statuses

    def cell(self, obj):
        raw = resolve(obj, self.value)
        text = fmt_value(raw, None if self.fmt in ("badge", "bool") else self.fmt)
        if self.fmt == "badge":
            code = resolve(obj, self.badge_value) if self.badge_value else raw
            label = text
            if self.badge_value is None:
                display = getattr(obj, f"get_{self.value}_display", None) if isinstance(
                    self.value, str) else None
                label = display() if callable(display) else text
            html = format_html('<span class="status status-{}" data-code="{}">{}</span>',
                               tone(code), code or "", label) if label else ""
            return raw, label, html
        if self.fmt == "bool":
            html = format_html('<i class="bi {}"></i>', "bi-check-lg text-success" if raw
                               else "bi-dash text-muted")
            return raw, "Yes" if raw else "No", html
        url = self.link(obj) if self.link else None
        html = format_html('<a href="{}">{}</a>', url, text) if url and text else text
        return raw, text, html

    @property
    def css(self):
        css = "text-end" if self.align == "end" or self.fmt in ("money", "qty", "pct") else ""
        if self.nowrap or (self.nowrap is None and self.fmt in NOWRAP):
            css = (css + " text-nowrap").strip()
        return css

    def sort_key(self, model):
        """The ``order_by`` field for this column, or None."""
        if self.sort is False or model is None:
            return None
        if isinstance(self.sort, str):
            return self.sort
        return db_path(model, self.value) if isinstance(self.value, str) else None


NOWRAP = ("money", "qty", "pct", "date", "datetime", "badge", "bool")


def db_path(model, path):
    """"product.name" -> "product__name" when every part is a concrete
    field (so it can be sorted on), else None."""
    parts = path.split(".")
    out = []
    for n, part in enumerate(parts):
        try:
            f = model._meta.get_field(part)
        except FieldDoesNotExist:
            return None
        if not f.concrete or f.many_to_many or f.one_to_many:
            return None
        out.append(part)
        if f.is_relation:
            model = f.related_model
        elif n != len(parts) - 1:
            return None
    return "__".join(out)


@dataclass
class Filter:
    param: str
    label: str
    choices: list = field(default_factory=list)   # [(value, label)]
    apply: Optional[Callable] = None              # fn(qs, value) -> qs; default field=value
    kind: str = "select"                          # select, date_from, date_to, text, check

    def filter(self, qs, value):
        if value in ("", None):
            return qs
        if self.apply:
            return self.apply(qs, value)
        return qs.filter(**{self.param: value})


def table_view(request, title, qs, columns, *, filters=(), search=(), per_page=50,
               new_url=None, new_label="New", intro="", actions=(), template="core/table.html",
               extra=None, export=True, filename=None, row_class=None, kpis=None):
    """Render a list screen, or its Excel / PDF export."""
    values = {f.param: request.GET.get(f.param, "") for f in filters}
    for f in filters:
        qs = f.filter(qs, values[f.param])
    q = request.GET.get("q", "").strip()
    if q and search:
        cond = Q()
        for name in search:
            cond |= Q(**{f"{name}__icontains": q})
        qs = qs.filter(cond).distinct()
    model = getattr(qs, "model", None)
    sortable = {c.sort_key(model): c for c in columns if c.sort_key(model)}
    sort = request.GET.get("sort", "")
    if sort.lstrip("-") in sortable:
        qs = qs.order_by(sort, "-pk")
    else:
        sort = ""
    fmt = request.GET.get("export")
    if export and fmt in ("xlsx", "pdf"):
        from .exports import excel_response, pdf_response

        cols = [c for c in columns if c.export]
        rows = [[c.cell(o)[0] if c.fmt in ("money", "qty", "pct", "date") else c.cell(o)[1]
                 for c in cols] for o in qs]
        tables = [{"title": title, "headers": [c.label for c in cols], "rows": rows}]
        ftext = ", ".join(f"{f.label}: {values[f.param]}" for f in filters if values[f.param])
        if q:
            ftext = (ftext + ", " if ftext else "") + f"search: {q}"
        name = filename or title.lower().replace(" ", "-")
        if fmt == "xlsx":
            return excel_response(f"{name}.xlsx", title, tables, request, ftext)
        return pdf_response(f"{name}.pdf", title, tables, request, ftext)
    if hasattr(qs, "ordered") and not qs.ordered:
        qs = qs.order_by("-pk")  # stable pages when the list has no ordering of its own
    page = Paginator(qs, per_page).get_page(request.GET.get("page"))
    rows = []
    for obj in page:
        cells, href = [], None
        for c in columns:
            raw, _text, html = c.cell(obj)
            css = c.css
            if c.nowrap is None and "text-nowrap" not in css and isinstance(
                    raw, (date, Decimal, int, float)) and not isinstance(raw, bool):
                css = (css + " text-nowrap").strip()
            if href is None and c.link and c.fmt not in ("badge", "bool"):
                href = c.link(obj)
            cells.append((html, css))
        rows.append({"obj": obj, "cls": row_class(obj) if row_class else "", "cells": cells,
                     "href": href})
    totals = None
    if any(c.total for c in columns):
        totals = []
        for c in columns:
            if c.total:
                s = sum((Decimal(resolve(o, c.value) or 0) for o in qs), Decimal(0))
                totals.append((fmt_value(s, c.fmt or "qty"), c.css))
            else:
                totals.append(("", ""))
    params = request.GET.copy()
    params.pop("page", None)
    params.pop("export", None)
    headers = []
    for c in columns:
        key = c.sort_key(model)
        h = {"label": c.label, "css": c.css, "sort": None, "dir": ""}
        if key:
            p = params.copy()
            p["sort"] = f"-{key}" if sort == key else key
            h["sort"] = "?" + p.urlencode()
            h["dir"] = "asc" if sort == key else "desc" if sort == f"-{key}" else ""
        headers.append(h)
    chips = []
    for f in filters:
        v = values[f.param]
        if v in ("", None):
            continue
        shown = dict((str(a), b) for a, b in f.choices).get(str(v), v)
        if f.kind == "check":
            shown = ""
        elif f.kind in ("date_from", "date_to"):
            shown = v
        p = params.copy()
        p.pop(f.param, None)
        chips.append({"label": f.label, "value": shown, "remove": "?" + p.urlencode()})
    if q:
        p = params.copy()
        p.pop("q", None)
        chips.append({"label": "Search", "value": q, "remove": "?" + p.urlencode()})
    ctx = {"title": title, "intro": intro, "columns": columns, "rows": rows, "page_obj": page,
           "filters": [(f, values[f.param]) for f in filters], "q": q, "searchable": bool(search),
           "new_url": new_url, "new_label": new_label, "actions": actions, "totals": totals,
           "export": export, "querystring": params.urlencode(), "kpis": kpis or [],
           "headers": headers, "chips": chips, "count": page.paginator.count, "sort": sort,
           "clear_url": "?" + (f"sort={sort}" if sort else "")}
    ctx.update(extra or {})
    return render(request, template, ctx)
