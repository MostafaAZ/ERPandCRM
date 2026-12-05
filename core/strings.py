"""Interface text that templates translate from a variable (so
``makemessages`` cannot see it there). Marked here for the catalogue."""
from django.utils.translation import gettext_noop as N_

STRINGS = [
    # Menu groups (core.registry.NAV_GROUPS)
    N_("Reports"), N_("Configuration"),
    # Greetings on the home page
    N_("Good morning"), N_("Good afternoon"), N_("Good evening"),
    # Empty states and list chips
    N_("Nothing here yet."), N_("Nothing matches these filters."),
    N_("Nothing matches this search."), N_("Nothing waiting for you right now."),
    N_("No changes recorded yet."), N_("Search"), N_("New"),
    # Forms
    N_("Save"), N_("Other details"),
    # Status scale (core.status.LABELS)
    N_("Draft"), N_("Waiting"), N_("In progress"), N_("Done"), N_("Cancelled or blocked"),
]
