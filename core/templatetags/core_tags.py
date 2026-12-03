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
