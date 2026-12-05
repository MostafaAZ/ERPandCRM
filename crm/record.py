"""What a lead, opportunity or account page shows: the next step, the one
primary action, related counters and the timeline."""
from django.utils import timezone

from core.models import AuditLog

from . import integrations
from .models import ActivityType, Lead

EARLY_STAGE = 40   # below this probability an opportunity is still being worked up
LATE_STAGE = 80    # from this probability the deal is about to be decided


def next_activity(activities):
    """The first open activity (overdue first, then by date)."""
    planned = [a for a in activities if not a.done]
    return min(planned, key=lambda a: (a.due_date, a.due_time or timezone.datetime.min.time(),
                                       a.pk)) if planned else None


def first_type(company, category):
    return ActivityType.objects.filter(company=company, category=category,
                                       is_active=True).first()


def primary_action(lead, docs, next_act, can_edit):
    """The one main button for the record: {key, label, icon, url, post, hint}."""
    if not can_edit or lead.status != "open":
        return None
    base = f"/crm/leads/{lead.pk}/"
    if lead.kind == Lead.LEAD:
        return {"key": "qualify", "label": "Qualify", "icon": "bi-check2-circle",
                "url": base + "convert/", "post": False,
                "hint": "Check the need and the customer, then turn the lead into an "
                        "opportunity."}
    prob = lead.stage.probability if lead.stage_id else 0
    has_quote = any(d["is_quotation"] or d["is_order"] for d in docs)
    if has_quote or prob >= LATE_STAGE:
        return {"key": "won", "label": "Mark won", "icon": "bi-trophy", "url": base + "won/",
                "post": True, "hint": "A quotation or order exists, or the deal is in its "
                                      "last stage: record the result."}
    can_quote = bool(lead.partner_id) and lead.products.exists()
    if prob >= EARLY_STAGE and can_quote:
        return {"key": "quotation", "label": "Create quotation",
                "icon": "bi-file-earmark-text", "url": base + "quotation/", "post": True,
                "hint": "The customer and products are known: send them prices."}
    if next_act is None:
        visit = first_type(lead.company, ActivityType.VISIT)
        return {"key": "schedule", "label": "Schedule visit", "icon": "bi-calendar-plus",
                "url": f"/crm/activities/new/?lead={lead.pk}"
                       f"{f'&type={visit.pk}' if visit else ''}&next={base}",
                "post": False, "hint": "Nothing is planned on this opportunity."}
    return {"key": "log", "label": "Log visit", "icon": "bi-geo",
            "url": f"/crm/log/?kind=visit&lead={lead.pk}&next={base}", "post": False,
            "hint": "Record what happened on your last visit or call."}


ACTION_ICONS = {"create": "bi-plus-circle", "stage": "bi-signpost", "won": "bi-trophy",
                "lost": "bi-x-circle", "restore": "bi-arrow-counterclockwise",
                "assign": "bi-person-check", "convert": "bi-arrow-right-circle",
                "merge": "bi-intersect", "plan": "bi-list-check", "update": "bi-pencil"}


def timeline(lead, activities, limit=60):
    """History of the record, newest first: done activities and audited changes."""
    items = []
    for a in activities:
        if a.done:
            items.append({"when": a.done_at or timezone.now(), "icon": a.activity_type.icon
                          or "bi-check2", "kind": "activity", "title": a.summary,
                          "detail": a.outcome, "user": a.user, "url": a.get_absolute_url(),
                          "label": a.activity_type.name})
    for e in AuditLog.objects.filter(company=lead.company, record_ref=f"CRM-{lead.pk}") \
            .select_related("user").order_by("-timestamp")[:limit]:
        items.append({"when": e.timestamp, "icon": ACTION_ICONS.get(e.action, "bi-dot"),
                      "kind": "change", "title": e.description, "detail": "", "user": e.user,
                      "url": "", "label": e.action.replace("-", " ").capitalize()})
    items.sort(key=lambda x: x["when"], reverse=True)
    return items[:limit]


def lead_context(lead, activities, can_edit):
    docs = integrations.opportunity_documents(lead) if lead.kind == Lead.OPPORTUNITY else []
    nxt = next_activity(activities)
    return {
        "docs": docs, "next_act": nxt,
        "primary": primary_action(lead, docs, nxt, can_edit),
        "counts": {"quotations": sum(1 for d in docs if d["is_quotation"]),
                   "orders": sum(1 for d in docs if d["is_order"]),
                   "activities": len(activities),
                   "open_activities": sum(1 for a in activities if not a.done)},
        "timeline": timeline(lead, activities)}
