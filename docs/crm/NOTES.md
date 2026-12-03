# CRM – working notes

Notes for whoever merges the ERP and CRM branches, and for the next phase.
For the feature plan see `PLAN.md`; for what the CRM needs from the shared
apps see `FOUNDATION_REQUESTS.md`.

## Layout

| Part | File |
|---|---|
| Models (all company-scoped) | `crm/models.py` |
| Business logic: stages, probability, won/lost, scoring, assignment, conversion, merging, plans, routes, segments, campaigns | `crm/services.py` |
| Who sees and edits what | `crm/access.py` |
| Roles, rules, menu, search, tasks, reminders, daily job, demo seed | `crm/hooks.py` |
| ERP integration points | `crm/integrations.py` |
| Reports, briefing, PDF/Excel export | `crm/reports.py`, `crm/briefing.py`, `crm/exports.py` |
| CSV lead import | `crm/importers.py` |
| Demo data (fictional) | `crm/seed.py` |
| Tests | `crm/tests/` |

## ERP integration points

Every function in `crm/integrations.py` checks whether the ERP app is
installed and whether its `services` module has the function named in
`docs/ARCHITECTURE.md`. If so it calls it; if not it uses a stub. Nothing in
the CRM has to change when the branches merge, apart from the points listed
under "After the merge".

The CRM settings screen (`/crm/settings/`) shows which of the three are
connected (`integrations.status_summary()`).

### 1. "New quotation" on an opportunity

- **Where:** the "New quotation" button on an opportunity
  (`POST /crm/leads/<id>/quotation/`, `views.leads.lead_quotation`).
- **Calls:** `sales.services.create_quotation(company=, customer=, lines=,
  user=, origin=, note=)`, with one line per product of interest
  (`product`, `quantity`, and `price_unit` when the rep entered one).
  `origin` is "CRM opportunity CRM/2026/00012".
- **Before the call:** the opportunity needs a customer and at least one
  product. The opportunity page also lists `Product.sale_blockers(customer)`
  for each product (missing licence, unregistered product, cold chain), so
  the rep sees problems before asking for a quotation.
- **Stub:** raises `IntegrationUnavailable`; the button shows "Quotations are
  made in the ERP sales app, which is not installed yet." and nothing is
  created.
- **After:** redirects to `quotation.get_absolute_url()` and audits it on the
  opportunity.

### 2. Near-expiry offer activities linked to a lot

- **Where:** activity type category "Near-expiry offer". The activity holds the
  product, offered quantity and price, the lot number (`lot_ref`), the lot's
  expiry date (`lot_expiry`), a numeric `lot_id`, and the customer's answer
  (`offer_outcome`: pending / accepted / declined).
- **Calls:** `inventory.services.near_expiry_lots(company, product=,
  customer=)`. The offer form lists the lots that may be sold to that
  customer, and `integrations.lot_url(activity)` links to the lot.
- **Stub:** an empty list and no link. Reps type the lot number and expiry by
  hand.
- **Reminder:** `crm_offer_followup_days` (5) days after a pending offer, the
  reps and the sales manager get "Follow up … on the … offer", with high
  priority when the lot expires within 90 days.

### 3. Purchase history and lapsed-customer detection

- **Where:** the account page (last order, revenue and orders in 12 months, top
  products), the "Lapsed customers" report, the lapsed-customer reminder, the
  CRM briefing and the daily job that sets account status to "lapsed".
- **Calls:** `sales.services.customer_sales_summary(company, customer)`.
- **Stub:** the same figures from won CRM opportunities and their products of
  interest. The result carries `"source": "crm"` (or `"erp"`), and screens
  and reminders say which source they used.
- **Rule:** a customer is lapsed when they placed at least
  `crm_lapsed_min_orders` (4) orders in the last 12 months but none in the
  last `crm_lapsed_customer_days` (90) days. Both are business rules that can
  be changed per company.

## After the merge

1. **`Activity.lot_id` becomes a foreign key.** It is a plain integer now
   because `inventory.Lot` does not exist on this branch. After the merge,
   add a migration in `crm` that changes it to
   `ForeignKey("inventory.Lot", null=True, blank=True, on_delete=SET_NULL)`
   (the column name stays `lot_id`, so data is kept), and let the offer
   form pick from `near_expiry_lots()` instead of typing the lot.
   `lot_ref` and `lot_expiry` stay as a snapshot of what was offered.
2. **Purchase history switches to the ERP by itself.** Check the lapsed-customer
   report against real sales; consider counting only invoiced orders.
3. **Won opportunities and sales orders.** Phase 1 marks an opportunity won by
   hand. Once quotations exist, the sales app could tell the CRM when a
   quotation made from an opportunity is confirmed
   (e.g. `crm.services.mark_won`). This needs an agreed hook and is not built.
4. **Briefing.** If the foundation adds a shared executive briefing
   (FOUNDATION_REQUESTS 2), register `crm.briefing.build` there and keep
   `/crm/briefing/` as the detailed page.

## Decisions taken without a foundation change

- **Reminders are role-based.** Overdue-activity reminders go to the sales
  manager, one per rep; reps see their own overdue work on "My CRM", in the
  dashboard tasks and through a daily notification (FOUNDATION_REQUESTS 1).
- **Product lines.** `crm.ProductLine` groups product categories (for example
  "Vaccines and medicaments", "Feed additives"). Teams, assignment rules,
  campaigns and per-line account reps use it (FOUNDATION_REQUESTS 3 and 4).
- **"My CRM" at `/crm/my/`** because the shell marks prefix matches as active
  (FOUNDATION_REQUESTS 6).
- **Stages** are shared by default; a team can have its own pipeline (the demo
  feed additives team uses trial stages). Probability follows the stage
  unless a rep sets it by hand; only a won stage is 100%.
- **Merging** keeps the given record, else the oldest opportunity, else the
  oldest lead. Empty fields are filled from the others; products, activities
  and campaign targets move to it; the others are closed and point to it.
- **Assignment** picks the first matching rule (by sequence); within a team,
  the member who covers the lead's region with the fewest open records and
  under their limit.
- **Scoring** is a sum of rule points, capped at 100. Hot and warm thresholds
  are business rules (`crm_score_hot`, `crm_score_warm`).

## Demo data

`python manage.py seed_demo` adds, after the foundation seed: two product
lines, two teams (vaccines and medicaments for the Delta, with two reps;
feed additives with its own trial pipeline), a feed additives rep
(`feedrep@demo.example`) and a marketing officer
(`marketing@demo.example`), stages, activity types and plans, scoring and
assignment rules, account profiles with key people, new leads (one a
duplicate), an open pipeline, won and lost history including a lapsed feed
mill, overdue activities, a pending near-expiry offer, a visit route, three
segments, a running winter ND/IB vaccination campaign and a draft outbreak
campaign, and this month's targets. All names, people and figures are
invented.

## Tests

`python manage.py test crm --settings=config.settings.test` covers stages
and probability, won/lost/restore, scoring, assignment rules, conversion
(create and link customer, merge on conversion), duplicate detection and
merging, CSV import, activities and plans, route ordering, every CRM
reminder and the daily job, segments and campaigns, the integration stubs,
PDF and Excel exports, the main forms, and a smoke test that opens every CRM
screen for every role.
