from django import template

from .. import contact
from ..access import can_edit_activity

register = template.Library()


@register.filter
def can_close(activity, user):
    """The user may mark this open activity as done."""
    return not activity.done and can_edit_activity(user, activity)


@register.simple_tag(takes_context=True)
def contact_links(context, partner=None, phone=""):
    """Call / WhatsApp / map links for a partner or a phone number."""
    request = context.get("request")
    return contact.links_for(partner, phone, getattr(request, "company", None))


@register.inclusion_tag("crm/_contact_links.html", takes_context=True)
def contact_buttons(context, partner=None, phone="", size="sm", labels=True):
    request = context.get("request")
    return {"l": contact.links_for(partner, phone, getattr(request, "company", None)),
            "size": size, "labels": labels}


@register.inclusion_tag("crm/_quick_log.html", takes_context=True)
def quick_log(context, partner=None, lead=None, size="sm"):
    request = context.get("request")
    return {"partner": partner, "lead": lead, "size": size,
            "next": request.get_full_path() if request else ""}


@register.filter
def split_pairs(value):
    """"a:A,b:B" → [("a", "A"), ("b", "B")] for small fixed option lists."""
    return [tuple(p.split(":", 1)) for p in value.split(",") if ":" in p]
