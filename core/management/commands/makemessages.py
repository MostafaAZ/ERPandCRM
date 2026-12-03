"""``makemessages`` that also collects the labels the shell builds screens
from: list columns and filters, menu items and sections, list titles and
dashboard KPIs. Templates translate them with ``{% translate label %}``."""
from django.core.management.commands import makemessages


class Command(makemessages.Command):
    xgettext_options = makemessages.Command.xgettext_options + [
        "--keyword=Col", "--keyword=Filter:2", "--keyword=NavItem", "--keyword=register_nav:2",
        "--keyword=table_view:2", "--keyword=Kpi:2", "--keyword=N_",
    ]
