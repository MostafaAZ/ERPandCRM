"""Extension points that let each app plug into the shell without editing core.

Every app registers what it adds in its own ``hooks.py``, which its
``AppConfig.ready()`` imports. Nothing here needs to change when an app is
added, so the ERP and CRM branches never edit the same lines.

    from core import registry
    from core.registry import NavItem

    registry.register_role("sales_manager", "Sales Manager")
    registry.register_rule("min_sale_shelf_life_days", "Minimum shelf life at sale",
                           90, unit="days", min_value=0, max_value=730, module="sales")
    registry.register_nav("sales", "Sales", "bi-cart", order=30, items=[
        NavItem("Quotations", "sales:quotations", roles=("sales",)),
        NavItem("Sales analysis", "sales:analysis", group="reports"),
        NavItem("Price lists", "sales:pricelists", group="config"),
    ])
    registry.register_search(search_orders)       # fn(request, q) -> [SearchResult]
    registry.register_tasks(my_tasks)             # fn(request) -> [Task]
    registry.register_reminders(make_reminders)   # fn(company) -> [ReminderSpec]
    registry.register_daily_job(expiry_scan)      # fn(company) -> None, run daily
    registry.register_seed(seed_sales, order=30)  # fn(company, stdout) -> None
"""
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------
ROLES: dict[str, dict] = {}


def register_role(code, name, description="", order=100):
    """Declare a role. Roles are synced to the ``core.Role`` table after
    ``migrate`` and when the demo data is seeded."""
    ROLES[code] = {"name": name, "description": description, "order": order}


# ---------------------------------------------------------------------------
# Business rules
# ---------------------------------------------------------------------------
@dataclass
class RuleSpec:
    key: str
    name: str
    default: Decimal
    unit: str = ""
    min_value: Optional[Decimal] = None
    max_value: Optional[Decimal] = None
    description: str = ""
    module: str = "general"


RULES: dict[str, RuleSpec] = {}


def register_rule(key, name, default, unit="", min_value=None, max_value=None,
                  description="", module="general"):
    """Declare a configurable business rule with its default value. Read it
    with ``core.rules.rule(key, company)``."""
    dec = (lambda v: None if v is None else Decimal(str(v)))
    RULES[key] = RuleSpec(key, name, Decimal(str(default)), unit, dec(min_value),
                          dec(max_value), description, module)


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------
@dataclass
class NavItem:
    label: str
    url_name: str
    roles: tuple = ()          # empty: every signed-in user
    badge: Optional[Callable] = None   # fn(request) -> int
    order: int = 100
    group: str = ""            # "" daily work, "reports" or "config" (collapsed)
    exact: bool = False        # active only on its own URL, not on pages below it


@dataclass
class NavSection:
    key: str
    title: str
    icon: str
    order: int = 100
    items: list = field(default_factory=list)


NAV: dict[str, NavSection] = {}

# Menu groups inside a module, in display order. Configuration starts collapsed.
NAV_GROUPS = [("", ""), ("reports", "Reports"), ("config", "Configuration")]


def register_nav(key, title, icon, order=100, items=()):
    """Add a menu section, or add items to an existing section with the same
    key (so two apps can share a section such as "Sales")."""
    section = NAV.get(key)
    if section is None:
        section = NAV[key] = NavSection(key, title, icon, order)
    section.items.extend(items)
    section.items.sort(key=lambda i: i.order)


# ---------------------------------------------------------------------------
# Global search, dashboard tasks and reminders
# ---------------------------------------------------------------------------
@dataclass
class SearchResult:
    group: str
    label: str
    url: str
    detail: str = ""


@dataclass
class Task:
    """A line under "Your tasks" on the dashboard: what is waiting and where."""
    label: str
    count: int
    url: str
    icon: str = "bi-check2-square"


@dataclass
class ReminderSpec:
    """A data-based reminder. Explains itself in four parts."""
    key: str
    kind: str
    roles: list
    title: str
    explain: str
    impact: str
    recommendation: str
    basis: str
    url: str = ""
    action_label: str = ""
    priority: str = "medium"
    users: list = field(default_factory=list)  # user ids who also see it


SEARCH: list[Callable] = []
TASKS: list[Callable] = []
REMINDERS: list[Callable] = []


def register_search(fn):
    SEARCH.append(fn)
    return fn


def register_tasks(fn):
    TASKS.append(fn)
    return fn


def register_reminders(fn):
    REMINDERS.append(fn)
    return fn


# ---------------------------------------------------------------------------
# Daily jobs and demo data
# ---------------------------------------------------------------------------
DAILY_JOBS: list[Callable] = []
SEEDERS: list[tuple] = []


def register_daily_job(fn):
    """Run once a day per company by ``manage.py run_daily_jobs``."""
    DAILY_JOBS.append(fn)
    return fn


def register_seed(fn, order=100):
    """Add demo data in ``manage.py seed_demo``. Called in ``order`` with the demo
    company after the foundation data (users, contacts, products) exists."""
    SEEDERS.append((order, fn))
    SEEDERS.sort(key=lambda x: x[0])
    return fn
