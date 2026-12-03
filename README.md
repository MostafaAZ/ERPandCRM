# Animal Health ERP & CRM

An ERP and CRM for animal-health companies: importers, distributors and
manufacturers of veterinary medicines, vaccines and feed additives. It grows
out of the Theis graduation project and is built on Django.

What makes it specific to animal health:

- Products carry registrations per country, target species with meat / milk /
  egg withdrawal periods, active ingredients, storage conditions (cold chain),
  prescription and controlled status, and lot and expiry tracking.
- Customers carry their business type (vet clinic, farm, feed mill,
  distributor...), species served, herd or flock size, cold-chain capability
  and trading licences verified by Regulatory Affairs.
- A sale is checked against all of these (`Product.sale_blockers`).

**Status:** phase 1 is merged on `main`: the foundation (users and roles,
companies, reference data, contacts, products), the ERP (inventory, purchase
and planning, sales, accounting, reporting) and the CRM (leads and pipeline,
activities and visit routes, teams, campaigns, reports). See
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/erp/`](docs/erp/) and
[`docs/crm/`](docs/crm/).

## Run it on Windows (double-click)

Two launchers sit in the project folder:

- **ERP System.bat** opens the ERP (inventory, purchase, sales, accounting,
  reporting) at http://localhost:8000
- **CRM System.bat** opens the CRM (pipeline, activities, campaigns) at
  http://localhost:8001

The first run needs Python 3.11+ installed (python.org, with "Add to PATH"
ticked). It creates `.venv`, installs the requirements, sets up the database
and loads the demo data, which takes a few minutes. Later runs start in
seconds. Both launchers share one database, so a quotation made from the CRM
shows up in the ERP. You can run both at once and log in to each separately.
Each server runs in a minimised window; close that window to stop it.

## Run it (any system)

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo           # fictional demo company; --reset to start over
python manage.py runserver
```

Open http://localhost:8000 and log in as `admin@demo.example` (or `sales@`,
`finance@`, `regulatory@`, `procurement@`, `warehouse@`, `qa@`, `gm@`,
`ceo@`... `@demo.example`) with the password `Demo2026pass`. After the
password, enter the 6-digit code; in development it is shown on screen.

Daily jobs (licence and registration alerts and reminders; the ERP apps add their own, such as expiry scans):

```bash
python manage.py run_daily_jobs
```

## Tests

```bash
python manage.py test --settings=config.settings.test
```

## Production notes

Set `DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`,
`FIELD_ENCRYPTION_KEY` (a Fernet key), `DATABASE_ENGINE=postgresql` with
`DATABASE_*`, a real `DJANGO_EMAIL_BACKEND`, and serve over HTTPS.
