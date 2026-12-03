from django import template

from ..access import can_edit_activity

register = template.Library()


@register.filter
def can_close(activity, user):
    """The user may mark this open activity as done."""
    return not activity.done and can_edit_activity(user, activity)
