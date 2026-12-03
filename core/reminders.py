"""Data-based reminders.

Apps register generator functions with ``registry.register_reminders``. Each
generator takes a company and returns ``ReminderSpec`` objects for the work
the data says is due right now. ``generate`` opens new reminders, refreshes
open ones, reopens snoozed ones whose snooze has ended and resolves the ones
whose condition has cleared.
"""
from django.utils import timezone

from .models import Reminder, User
from .registry import REMINDERS
from .services import notify as notify_users
from .services import notify_roles


def generate(company, notify=True):
    today = timezone.localdate()
    now = timezone.now()
    specs = {}
    for fn in REMINDERS:
        for spec in fn(company) or []:
            specs[spec.key] = spec
    existing = {r.key: r for r in Reminder.objects.filter(company=company)}
    opened = 0
    for key, s in specs.items():
        fields = dict(kind=s.kind, roles=list(s.roles), users=list(s.users or []),
                      title=s.title, explain=s.explain,
                      impact=s.impact, recommendation=s.recommendation, basis=s.basis,
                      url=s.url, action_label=s.action_label, priority=s.priority,
                      updated_at=now)
        r = existing.get(key)
        if r is None:
            Reminder.objects.create(company=company, key=key, **fields)
            opened += 1
            if notify:
                if s.roles:
                    notify_roles(s.roles, f"Reminder: {s.title}", "/reminders/", email=False,
                                 company=company)
                users = User.objects.filter(pk__in=s.users or [], is_active=True)
                if users:
                    notify_users([u for u in users if not u.has_role(*s.roles)],
                                 f"Reminder: {s.title}", "/reminders/", email=False)
            continue
        if r.status == Reminder.RESOLVED or (
                r.status == Reminder.SNOOZED and r.snoozed_until and r.snoozed_until <= today):
            r.status = Reminder.OPEN
            r.snoozed_until = None
        for k, v in fields.items():
            setattr(r, k, v)
        r.save()
    # Conditions that cleared: resolve open or snoozed reminders.
    for key, r in existing.items():
        if key not in specs and r.status in (Reminder.OPEN, Reminder.SNOOZED):
            r.status = Reminder.RESOLVED
            r.updated_at = now
            r.save(update_fields=["status", "updated_at"])
    return opened


def for_user(user, company, statuses=(Reminder.OPEN,)):
    qs = Reminder.objects.filter(company=company, status__in=statuses)
    return [r for r in qs if r.visible_to(user)]
