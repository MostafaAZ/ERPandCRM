from decimal import Decimal

from django import template

register = template.Library()


@register.filter
def money(value, currency=None):
    """1234.5 -> '1,234.50 EGP'."""
    if value in (None, ""):
        return ""
    text = f"{Decimal(value):,.2f}"
    return f"{text} {currency}" if currency else text


@register.filter
def qty(value):
    if value in (None, ""):
        return ""
    d = Decimal(value)
    return f"{int(d):,}" if d == d.to_integral() else f"{d.normalize():,f}"


@register.filter
def attr(obj, name):
    """Read an attribute or call a getter for generic list templates."""
    for part in name.split("."):
        if obj is None:
            return ""
        display = getattr(obj, f"get_{part}_display", None)
        obj = display() if callable(display) else getattr(obj, part, "")
        if callable(obj) and not hasattr(obj, "all"):
            obj = obj()
    return obj


@register.simple_tag
def status_badge(code, label=None):
    """<span> in the shared status colours: ``{% status_badge o.state o.get_state_display %}``."""
    from django.utils.html import format_html
    from django.utils.translation import gettext

    from core.status import tone

    text = gettext(str(label)) if label not in (None, "") else str(code or "").replace(
        "_", " ").capitalize()
    return format_html('<span class="status status-{}" data-code="{}">{}</span>',
                       tone(code), code or "", text)


@register.simple_tag
def status_steps(choices, current, skip=(), stopped=None):
    """Steps for ``core/_status_steps.html`` from a model's state choices.

        {% status_steps order.STATES order.state skip="cancel" as steps %}
        {% include "core/_status_steps.html" %}

    ``skip``: codes to leave out (comma-separated or a list), e.g. the
    cancelled state, which is shown as the status badge instead."""
    if isinstance(skip, str):
        skip = [s.strip() for s in skip.split(",") if s.strip()]
    codes = [(c, label) for c, label in choices if c not in skip]
    pos = next((n for n, (c, _) in enumerate(codes) if c == current), None)
    out = []
    for n, (c, label) in enumerate(codes):
        state = "next" if pos is None or n > pos else "current" if n == pos else "done"
        out.append({"code": c, "label": label, "state": state})
    if pos is not None and pos == len(codes) - 1:
        out[-1]["state"] = "done"
    return out


@register.simple_tag(takes_context=True)
def history_for(context, record_ref, limit=50):
    """Audit entries of one record, for the History tab:
    ``{% history_for "SO-12" as entries %}``."""
    from core.models import AuditLog

    request = context.get("request")
    company = getattr(request, "company", None)
    if not record_ref or company is None:
        return []
    return list(AuditLog.objects.filter(company=company, record_ref=record_ref)
                .select_related("user")[:limit])


@register.filter
def nowrap_cls(fmt):
    return "text-nowrap" if fmt in ("date", "datetime", "money", "qty", "pct", "code") else ""


@register.simple_tag
def form_sections(form, sections=None):
    """Group a form's visible fields under headings.

    ``sections`` (the view's ``field_sections``, else the form's ``sections``
    attribute) is
    ``[("Heading", ["field", ...]), ...]`` or with a help line
    ``[("Heading", ["field"], "Help"), ...]``. Fields left out follow in a last
    section without a heading."""
    sections = sections or getattr(form, "sections", None) or []
    visible = {f.name: f for f in form.visible_fields()}
    out, used = [], set()
    for sec in sections:
        if not isinstance(sec, (list, tuple)) or len(sec) < 2:
            continue
        title, names = sec[0], sec[1]
        fields = [visible[n] for n in names if n in visible]
        used.update(f.name for f in fields)
        if fields:
            out.append({"title": title, "fields": fields, "help": sec[2] if len(sec) > 2 else ""})
    rest = [f for n, f in visible.items() if n not in used]
    if rest:
        out.append({"title": "Other details" if out else "", "fields": rest, "help": ""})
    return out


@register.simple_tag
def form_errors(form=None, formsets=None):
    """Every error of a form and its line formsets, for the summary at the
    top: [{"label", "message", "anchor"}]."""
    out = []

    def add(f, prefix=""):
        if f is None or not getattr(f, "is_bound", False) or not f.errors:
            return
        for e in f.non_field_errors():
            out.append({"label": prefix, "message": e, "anchor": ""})
        for name, errs in f.errors.items():
            if name == "__all__":
                continue
            field = f.fields.get(name)
            label = str(field.label or name) if field else name
            for e in errs:
                out.append({"label": f"{prefix} {label}".strip(), "message": e,
                            "anchor": f"field-{f.add_prefix(name)}" if not prefix else
                            f"id_{f.add_prefix(name)}"})

    add(form)
    for fs in formsets or []:
        formset = fs.get("formset") if isinstance(fs, dict) else fs
        if formset is None or not formset.is_bound:
            continue
        for e in formset.non_form_errors():
            out.append({"label": str(fs.get("title", "")) if isinstance(fs, dict) else "",
                        "message": e, "anchor": ""})
        for n, f in enumerate(formset.forms, 1):
            add(f, f"#{n}")
    return out
