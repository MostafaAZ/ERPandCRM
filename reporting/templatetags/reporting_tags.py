from datetime import date
from decimal import Decimal

from django import template

register = template.Library()


@register.filter
def rcell(v):
    """Table cell for the dashboards: numbers right-aligned by the template."""
    if v is None or v == "":
        return "—"
    if isinstance(v, Decimal):
        places = min(2, max(0, -v.normalize().as_tuple().exponent))
        return f"{v:,.{places}f}"
    if isinstance(v, (int, float)):
        return f"{v:,}"
    if isinstance(v, date):
        return f"{v:%d %b %Y}"
    return v


@register.filter
def is_num(v):
    return isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)
