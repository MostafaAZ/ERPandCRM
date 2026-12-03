# Working in this repository

- Read `docs/ARCHITECTURE.md` first. It says which branch owns which apps and how
  apps plug into the shell (`core/registry.py` via each app's `hooks.py`).
- The ERP and CRM are built in parallel on separate branches. The CRM branch must
  not edit `config/` (except its own lines in `INSTALLED_APPS` and `config/urls.py`),
  `core/`, `contacts/` or `products/`. The ERP branch may extend those, additively only.
- Every business record is company-scoped: inherit `core.models.CompanyOwned` and filter
  with `.for_company(request.company)`.
- Protect views with `core.access.role_required`, audit changes with
  `core.services.audit`, read thresholds with `core.rules.rule`.
- Use Odoo's documentation only as a functional reference. Never copy Odoo code,
  documentation text, names, branding or screen designs.
- Demo data is fictional. Never put real customer or company data in seeds or tests.
- Run `python manage.py test --settings=config.settings.test` before every push.
