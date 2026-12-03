"""Who may see and do what in the CRM."""
from django.db.models import Q

VIEW_ROLES = ("admin", "management", "gm", "sales_manager", "sales", "marketing")
EDIT_ROLES = ("admin", "sales_manager", "sales", "marketing")
MANAGE_ROLES = ("admin", "sales_manager")
CAMPAIGN_ROLES = ("admin", "sales_manager", "marketing")
REPORT_ROLES = ("admin", "management", "gm", "sales_manager", "sales", "marketing")
BRIEFING_ROLES = ("admin", "management", "gm", "sales_manager")
# Roles that see every lead and activity of the company, not only their own.
SEE_ALL_ROLES = ("admin", "management", "gm", "sales_manager", "marketing")


def sees_all(user):
    return user.has_role(*SEE_ALL_ROLES)


def lead_scope(user):
    """Q for the leads a rep may see: their own, their teams', and leads that
    nobody owns yet."""
    return (Q(user=user) | Q(team__members__user=user, team__members__is_active=True)
            | Q(team__isnull=True, user__isnull=True))


def visible_leads(request, include_inactive=True):
    from .models import Lead

    qs = Lead.objects.for_company(request.company)
    if not include_inactive:
        qs = qs.filter(active=True)
    if not sees_all(request.user):
        qs = qs.filter(lead_scope(request.user)).distinct()
    return qs


def can_edit_lead(user, lead):
    if not user.has_role(*EDIT_ROLES):
        return False
    if sees_all(user) and user.has_role("admin", "sales_manager", "marketing"):
        return True
    if lead.user_id in (None, user.pk):
        return True
    return bool(lead.team_id and lead.team.members.filter(user=user, is_active=True).exists())


def visible_activities(request):
    from .models import Activity

    qs = Activity.objects.for_company(request.company)
    if not sees_all(request.user):
        # Own activities, and teammates' activities on leads the user can see.
        qs = qs.filter(Q(user=request.user) |
                       Q(lead__in=visible_leads(request).values("pk"))).distinct()
    return qs


def can_edit_activity(user, activity):
    return user.has_role(*EDIT_ROLES) and (
        activity.user_id == user.pk or user.has_role("admin", "sales_manager"))
