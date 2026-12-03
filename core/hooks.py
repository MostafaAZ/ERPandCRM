"""Roles, rules and menu entries the foundation declares."""
from . import registry
from .registry import NavItem

# Default roles for an animal-health distributor. Apps may register more.
for order, (code, name, desc) in enumerate([
    ("admin", "System Administrator", "Users, roles, companies, rules and reference data."),
    ("management", "Executive Management", "CEO, CFO, COO: approvals and analytics."),
    ("gm", "General Manager", "Runs a company: approves plans, adjustments and write-offs."),
    ("finance", "Finance Officer", "Invoices, payments, credit control."),
    ("accountant", "Accountant", "Journals, reconciliation, closing and reports."),
    ("sales_manager", "Sales Manager", "Leads a sales team and its pipeline."),
    ("sales", "Sales Representative", "Customers, opportunities, quotations, field visits."),
    ("procurement", "Procurement Officer", "Forecasts, purchase plans and purchase orders."),
    ("warehouse", "Warehouse Officer", "Receipts, transfers, picking and dispatch."),
    ("inventory", "Inventory Controller", "Stock records, counts and adjustments."),
    ("qa", "QA Officer", "Batch inspection, quarantine release, returns inspection."),
    ("regulatory", "Regulatory Affairs Officer",
     "Product registrations and customer licences."),
]):
    registry.register_role(code, name, desc, order=order)

registry.register_rule("max_failed_logins", "Failed logins before lock", 5, "attempts", 3, 10,
                       "Accounts lock after this many consecutive failed logins.",
                       module="security")
registry.register_rule("reminder_snooze_days", "Reminder snooze", 7, "days", 1, 60,
                       "How long 'Remind me later' hides a reminder.", module="general")
registry.register_rule("licence_alert_days", "Licence expiry alert", 30, "days", 1, 365,
                       "Regulatory Affairs is alerted this long before a customer or "
                       "supplier licence expires.", module="regulatory")
registry.register_rule("registration_alert_days", "Product registration expiry alert", 60,
                       "days", 1, 365,
                       "Regulatory Affairs is alerted this long before a product "
                       "registration expires.", module="regulatory")


def _unread(request):
    return request.user.notifications.filter(is_read=False).count()


def _open_reminders(request):
    from .reminders import for_user
    return len(for_user(request.user, request.company))


registry.register_nav("home", "Home", "bi-house-door", order=0, items=[
    NavItem("Dashboard", "core:dashboard", order=0),
    NavItem("Reminders", "core:reminders", badge=_open_reminders, order=10),
    NavItem("Notifications", "core:notifications", badge=_unread, order=20),
])
registry.register_nav("settings", "Settings", "bi-gear", order=900, items=[
    NavItem("Users", "core:users", roles=("admin",), order=0),
    NavItem("Companies", "core:companies", roles=("admin",), order=10),
    NavItem("Business rules", "core:rules", roles=("admin", "management"), order=20),
    NavItem("Reference data", "core:reference", roles=("admin",), order=30),
    NavItem("Exchange rates", "core:rates", roles=("admin", "finance", "accountant"),
            order=40),
    NavItem("Audit trail", "core:audit", roles=("admin", "management"), order=50),
])
