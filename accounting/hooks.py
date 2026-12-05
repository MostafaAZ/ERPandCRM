"""How the accounting app plugs into the shell (see core/registry.py)."""
from django.db.models import Q

from core import registry
from core.registry import NavItem, SearchResult, Task

from . import roles as R


def _connect():
    from inventory.models import ValuationLayer
    from inventory.signals import stock_valued

    from .services import on_stock_valued
    stock_valued.connect(on_stock_valued, sender=ValuationLayer,
                         dispatch_uid="accounting-stock-valued")


_connect()

registry.register_nav("accounting", "Accounting", "bi-journal-text", order=60, items=[
    NavItem("Customer invoices", "accounting:invoices", roles=R.VIEW, order=10),
    NavItem("Vendor bills", "accounting:bills", roles=R.VIEW + ("procurement",), order=11),
    NavItem("Payments", "accounting:payments", roles=R.VIEW, order=12),
    NavItem("Bank statements", "accounting:statements", roles=R.VIEW, order=13),
    NavItem("Journal entries", "accounting:entries", roles=R.VIEW, order=20),
    NavItem("Financial reports", "accounting:reports", roles=R.VIEW, order=30, group="reports"),
    NavItem("Chart of accounts", "accounting:accounts", roles=R.VIEW, order=40, group="config"),
    NavItem("Journals", "accounting:journals", roles=R.VIEW, order=41, group="config"),
    NavItem("Taxes", "accounting:taxes", roles=R.VIEW, order=42, group="config"),
    NavItem("Payment terms", "accounting:terms", roles=R.VIEW, order=43, group="config"),
    NavItem("Accounting settings", "accounting:settings", roles=R.CONFIG, order=49, group="config"),
])


@registry.register_search
def search_accounting(request, q):
    from .models import Invoice

    if not request.user.has_role(*R.VIEW):
        return []
    return [SearchResult("Invoices and bills", f"{i} – {i.partner}", i.get_absolute_url(),
                         f"{i.get_kind_display()} · {i.amount_total:,.2f} {i.currency}")
            for i in Invoice.objects.for_company(request.company).filter(
                Q(name__icontains=q) | Q(ref__icontains=q) | Q(partner__name__icontains=q)
            ).select_related("partner", "currency")[:15]]


@registry.register_tasks
def accounting_tasks(request):
    from .models import Invoice

    out = []
    if request.user.has_role(*R.POST):
        n = Invoice.objects.for_company(request.company).filter(state=Invoice.DRAFT).count()
        out.append(Task(f"{n} draft invoice(s) or bill(s) to validate", n,
                        "/accounting/bills/?state=draft", "bi-receipt"))
    return out


def _seed(company, stdout):
    from .demo import seed
    seed(company, stdout)


registry.register_seed(_seed, order=40)


def _seed_bank(company, stdout):
    from .demo import redate_stock_entries, seed_bank, seed_opening
    redate_stock_entries(company)
    seed_opening(company, stdout)
    seed_bank(company, stdout)


registry.register_seed(_seed_bank, order=95)
