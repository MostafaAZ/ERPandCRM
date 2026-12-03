from django.core.management.base import BaseCommand

from core import registry, reminders
from core.models import Company


class Command(BaseCommand):
    help = "Run the daily jobs of every app, then refresh reminders, for every company."

    def handle(self, *args, **opts):
        for company in Company.objects.filter(is_active=True):
            for job in registry.DAILY_JOBS:
                job(company)
            opened = reminders.generate(company)
            self.stdout.write(f"{company}: {len(registry.DAILY_JOBS)} jobs run, "
                              f"{opened} new reminders.")
