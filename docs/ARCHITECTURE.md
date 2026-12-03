# Architecture and branch contract

An ERP and CRM for animal-health companies: importers, distributors and
manufacturers of veterinary medicines, vaccines and feed additives. It grows
out of the Theis graduation project (github.com/MostafaAZ/Theis), generalised
so it is not tied to one company.

This file is the contract between the parallel **ERP** and **CRM** branches.
Read it before writing code. If something here has to change, say so in your
branch's notes file instead of silently working around it.

## Stack

- Python 3.11+, Django 5.2, server-rendered templates, Bootstrap 5 (vendored in
  `core/static/vendor`, so it works offline), Chart.js for charts.
- SQLite in development, PostgreSQL in production (`DATABASE_ENGINE=postgresql`).
- English and Arabic (RTL layout switches automatically). Templates mark text
  with `{% translate %}`; Arabic lives in `locale/ar/LC_MESSAGES/django.po`.
  `python manage.py makemessages -l ar` (core's version also collects `Col`,
  `Filter`, `NavItem`, `register_nav`, `table_view` and `Kpi` labels), then
  `compilemessages`. Commit both the `.po` and the `.mo`.
- Settings: `config/settings/base.py`; tests use `config/settings/test.py`.

## Who owns what

| Path | Owner | Others may |
|---|---|---|
| `config/`, `core/`, `contacts/`, `products/` | Foundation (on `main`). The **ERP branch** may extend them. | **CRM branch must not edit.** Ask in `docs/crm/FOUNDATION_REQUESTS.md`. |
| `inventory/`, `purchase/`, `sales/`, `accounting/`, `planning/`, `reporting/` (names may be refined in `docs/erp/PLAN.md`) | ERP branch | Read-only for CRM |
| `crm/` | CRM branch | Read-only for ERP |
| `docs/erp/` | ERP branch | – |
| `docs/crm/` | CRM branch | – |
| `config/settings/base.py` `INSTALLED_APPS`, `config/urls.py` | Shared | Add **one line per app** under your branch's comment marker; touch nothing else. |

Rules for the ERP branch when it extends a foundation app: changes must be
**additive** (new fields nullable or with defaults, new models, new
functions). Never rename or remove what is here, because the CRM branch builds
on it at the same time.

## The foundation

### `core`
- **Company** and multi-company: every business record belongs to a company.
  Inherit `core.models.CompanyOwned` and always filter with
  `Model.objects.for_company(request.company)`. `request.company` is set by
  `CompanyMiddleware`; users switch company from the top bar.
- **User** (login by email) with **roles** (`core.Role`, many per user),
  `user.has_role("sales", "sales_manager")`. Superusers hold every role.
  Two-factor login by emailed code (`REQUIRE_2FA`); in development the code is
  shown on screen. Accounts lock after `max_failed_logins`.
- **Reference data**: `Currency`, `ExchangeRate` (per company: 1 unit of the
  currency = `rate` in the company currency), `Country`, `Region`
  (governorates), `UomCategory` / `Uom` (with conversion), `Species`,
  `RegulatoryAuthority`, `ReasonCode` (free `kind`, e.g. `write-off`,
  `lost-reason`).
- **Sequence**: `Sequence.next(company, "so")` → `SO/2026/00001`
  (row-locked, resets yearly; pass `prefix=` the first time to choose it).
- **Business rules**: per-company thresholds, declared in code, edited under
  *Settings → Business rules*. Read with `core.rules.rule(key, company)` /
  `rule_int`.
- **Audit trail**: `core.services.audit(user, action, description, record_ref,
  old=, new=, request=)`. Append-only. Audit every create, change, approval and
  money or stock movement.
- **Notifications**: `notify(users, message, link)` /
  `notify_roles(codes, message, link, company=)` (in-app + email).
- **Reminders**: data-based reminders of recurring work, each explaining what
  the data shows, the impact, the recommendation and its basis. Apps register
  generators (below); `manage.py run_daily_jobs` refreshes them.
- **Money**: `core.services.convert(amount, from_ccy, to_ccy, company, date)`.
  Store money as `DecimalField`, never float.

### `contacts`
- **Partner**: companies and people (`parent` links a person or an extra
  invoice/delivery address to its company), `is_customer`, `is_vendor`,
  `partner_type` (vet clinic, poultry farm, feed mill, distributor...),
  `region`, `salesperson`, `species`, `herd_size`, `cold_chain_capable`, tags.
- **LicenceType / PartnerLicence**: trading licences with expiry and
  verification by Regulatory Affairs. `partner.can_buy_regulated()` and
  `partner.missing_licences_to_buy()` use the commercial (top) partner.

### `products`
- **Product** (per company): type (goods / consumable / service), category,
  unit and purchase unit, prices, lot or serial tracking, expiry tracking,
  shelf life (typical, minimum on receipt, minimum at sale), **storage
  condition** (`is_cold_chain`), dosage form, route, prescription-only,
  controlled, hazardous, manufacturer, origin, HS code.
- **ProductIngredient**, **ProductSpecies** (target species with meat / milk /
  egg withdrawal days), **ProductRegistration** (per country, with authority,
  status and expiry).
- **ProductCategory** marks whether products are *regulated* (need
  registration and a licensed buyer) and *expiring*.
- `product.sale_blockers(customer, expiry_date=None)` returns the reasons a
  sale is not allowed (not registered in the customer's country, no valid
  licence, cold chain not possible, too little shelf life). The sales and CRM
  apps should call it rather than re-implement the checks.
- Purchasing data (vendors, MOQ, lead times, vendor prices) is the purchase
  app's; stock and lots are the inventory app's.

## Plugging an app in (`core/registry.py`)

Each app has a `hooks.py`, imported from its `AppConfig.ready()`:

```python
# myapp/apps.py
class MyAppConfig(AppConfig):
    name = "myapp"
    def ready(self):
        from . import hooks  # noqa: F401
```

In `hooks.py`:

| Call | Effect |
|---|---|
| `register_role(code, name, description)` | New role (synced to the table after `migrate` and `seed_demo`) |
| `register_rule(key, name, default, unit, min, max, description, module)` | New business rule |
| `register_nav(key, title, icon, order, items=[NavItem(label, url_name, roles, badge, order)])` | Menu section; the same `key` from two apps merges into one section |
| `@register_search` `fn(request, q) -> [SearchResult]` | Results in the top-bar search |
| `@register_tasks` `fn(request) -> [Task]` | "Your tasks" lines on the dashboard |
| `@register_reminders` `fn(company) -> [ReminderSpec]` | Data-based reminders, seen by holders of `roles` and by the user ids in `users` (for one person's work, e.g. their own offer or quotation) |
| `@register_daily_job` `fn(company)` | Runs in `manage.py run_daily_jobs` |
| `register_seed(fn, order)` `fn(company, stdout)` | Demo data in `manage.py seed_demo` |

Menu section keys in use: `home` (0), `contacts` (10), `products` (20),
`settings` (900). Suggested: `crm` (15), `sales` (30), `purchase` (40),
`inventory` (50), `accounting` (60), `reporting` (80).

Default roles: `admin`, `management`, `gm`, `finance`, `accountant`,
`sales_manager`, `sales`, `procurement`, `warehouse`, `inventory`, `qa`,
`regulatory`.

## Screens and templates

- Extend `core/base.html` (`{% block content %}`); forms use
  `core/form.html` (pass `formsets=[{"title":..., "formset":...}]` for lines)
  and `core/_fields.html`. Lists: `core/crud_list.html`, pager
  `core/_pager.html`, reminder card `core/_reminder.html`. Template filters:
  `{% load core_tags %}` → `money`, `qty`, `attr`.
- Simple master-data screens: `core.crud.Crud(Model, Form, base="/x/", ...)`
  and `path("x/", include(crud.urls("x")))`.
- Protect views with `core.access.role_required(*role_codes)`.
- Styled forms: inherit `core.forms.StyledModelForm` / `StyledForm`.

## Tests

- `python manage.py test --settings=config.settings.test` must pass on every
  push.
- Use `core.testing.FoundationTestCase`: a company, one user per registered
  role (`self.users["sales"]`, `self.client_for("sales")`), a unit of measure,
  and `assert_nav_pages_render()` which loads every menu page for every role.

## Integration contract between ERP and CRM

The CRM is built before the ERP sales and inventory apps exist on its branch.
It codes against these functions through `crm/integrations.py`, with stubs
until the branches merge. The ERP branch implements them with these exact
signatures (and documents any change in `docs/erp/NOTES.md`):

```python
# sales/services.py  (ERP)
def create_quotation(*, company, customer, lines, user, origin="", note=""):
    """Create a draft quotation. ``lines``: list of dicts with ``product``
    (products.Product), ``quantity`` (Decimal), optional ``price_unit``
    (Decimal, default: pricelist / list price) and ``discount`` (percent).
    ``origin``: free text such as "CRM opportunity OPP/2026/00012".
    Returns the quotation; ``quotation.get_absolute_url()`` opens it."""

def customer_sales_summary(company, customer):
    """{"last_order_date": date|None, "revenue_12m": Decimal,
        "orders_12m": int, "top_products": [(Product, Decimal qty)]}"""

# inventory/services.py  (ERP)
def near_expiry_lots(company, product=None, customer=None):
    """Lots inside the near-expiry window that can still be sold, oldest
    expiry first. With ``customer``, only lots that pass
    ``product.sale_blockers(customer, expiry_date=lot.expiry_date)``.
    Each lot has: product, lot number, expiry_date, quantity available,
    get_absolute_url()."""
```

How the ERP implements them (branch `ERP`):

- `create_quotation` fills the price list, payment terms and salesperson from
  the customer's terms (`sales.CustomerTerms`) and the customer record, the
  warehouse from the company's first active warehouse, and the default sales
  tax (none for customers in another country). It raises
  `django.core.exceptions.ValidationError` when the partner is not a customer
  or the company has no warehouse. It does **not** run the sale checks: they
  run when the quotation is confirmed (licence, registration in the
  customer's country, cold chain, shelf life, credit hold, then credit limit
  and discount approval). `sales.services.check_order(quotation)` returns
  `(blockers, approvals, warnings)` if the CRM wants to show them early.
- `customer_sales_summary` counts confirmed orders by order date, revenue from
  posted invoices less credit notes (untaxed, company currency), and the top
  five products by quantity delivered (ordered, if nothing was delivered yet).

## Deliberately not here yet

B2B website / customer portal (phase 2), manufacturing, point of sale, HR and
payroll, Egyptian e-invoicing (ETA) integration, carrier integrations,
barcode hardware.
