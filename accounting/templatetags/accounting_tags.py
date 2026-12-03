from datetime import date
from decimal import Decimal

from django import template

from core.tables import fmt_value

register = template.Library()


@register.filter
def cell(value):
    """A report cell: amounts with two decimals, dates as 03 Dec 2026."""
    if isinstance(value, Decimal):
        return fmt_value(value, "money")
    if isinstance(value, date):
        return fmt_value(value, "date")
    return "" if value is None else value
