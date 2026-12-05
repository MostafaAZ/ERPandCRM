# CRM plan (phase 1)

The CRM half of the animal-health ERP + CRM. It lives in one Django app, `crm`,
on the `CRM` branch, and plugs into the shared shell through `crm/hooks.py`
(see `docs/ARCHITECTURE.md`). It does not edit `core`, `contacts` or
`products`; what it needs from them is listed in
[`FOUNDATION_REQUESTS.md`](FOUNDATION_REQUESTS.md). The ERP integration points
are described in [`NOTES.md`](NOTES.md).

Sources, used as follows:

- **Theis** (github.com/MostafaAZ/Theis): patterns we reuse and generalise:
  roles and role-protected screens, the append-only audit trail, data-based
  reminders with a four-part explanation (FR-108 to FR-114, UC-56/57), the
  executive briefing with a headline and a four-step analysis per chart
  (UC-54), PDF and Excel exports stamped with filters, user and time (UC-28),
  the UI style, and the sales-rep workflows: reps split by product line
  (vaccines and medicaments vs feed additives), customer offers of
  near-expiry lots with follow-up (FR-27, FR-111, UC-15), and lapsed regular
  customers (FR-111). Nothing is hard-coded: product lines, teams, stages,
  regions, account types and thresholds are data or business rules.
- **Odoo 20 CRM and Essentials documentation**: a functional checklist only.
  No code, text, names, branding or screen designs are copied. Section paths
  below are relative to `documentation/20.0/applications/`.

## Feature map

| # | Feature | What we build | Odoo doc sections used as checklist | Theis parts reused |
|---|---|---|---|---|
| 1 | **Accounts and key people** | `AccountProfile` one-to-one with `contacts.Partner`: account status (prospect / active / lapsed / lost), tier, potential, visit interval, competitors; reps per product line (`AccountRep`); key veterinarians and decision makers (`KeyPerson` → a person under the partner, with role and influence). Account type, species, herd size, region and licence status are read from the partner, not duplicated. Account screen: profile, people, open opportunities, activities, purchase history (ERP), licence state (`missing_licences_to_buy`). | `essentials/contacts` (companies vs individuals, linked people) | User↔product category split of sales reps; customer screen with offers |
| 2 | **Leads and opportunities** | One `Lead` record with type lead / opportunity. Manual entry, CSV import with preview and row errors, qualification (score + checklist), conversion to opportunity creating or linking the partner (and the contact person), pipeline kanban with stages per sales team (drag and drop), expected revenue, probability (automatic from the stage, manual override, restore), expected close date, products of interest (`LeadProduct`, checked with `product.sale_blockers`), lost with reason (`core.ReasonCode` kind `lost-reason`) and restore, duplicate detection (email, phone, partner, company name) and merging, assignment rules by territory, product line and account type (round robin with load balancing), rule-based scoring. | `sales/crm/acquire_leads/convert`, `…/pipeline/merge_similar`, `…/pipeline/lost_opportunities`, `…/track_leads/lead_scoring` (assignment part only), `essentials/stages`, `…/acquire_leads/email_manual` (manual entry and import only) | Rules as per-company business rules; audit of every change |
| 3 | **Activities** | `ActivityType` (call, meeting, field visit, task, near-expiry offer…; configurable, with default delay and follow-up type), `Activity` on a lead, an account and/or a campaign: due date, assignee, done with outcome. Field visits: day route (`VisitRoute`) ordered by hand or by nearest neighbour when coordinates exist, visit report, samples given (`ActivitySample`), products presented. Activity plans (`ActivityPlan` + steps with day offsets) launched on a lead or account. Overdue reminders through the foundation's reminder framework, dashboard tasks, daily notification to each rep. Month calendar and "my activities" (overdue / today / upcoming). | `essentials/activities`, `sales/crm/optimize/utilize_activities` (activity plans, overview only) | Reminders (UC-56/57), offer follow-up |
| 4 | **Sales teams and territories** | `ProductLine` (a set of product categories), `SalesTeam` (product line, regions, leader, own pipeline stages), `TeamMember` (rep, territories, may receive automatic assignments, max open leads), `SalesTarget` per team or rep per month (revenue, won deals, visits) with achievement. | `sales/crm/pipeline/manage_sales_teams` | Reps split by product line and region |
| 5 | **Campaigns** | `Segment` (saved criteria: account type, species, regions, minimum herd size, account status, product line, rep), `Campaign` (vaccination season, disease outbreak, launch; dates, products, species, regions, budget, target revenue), target list built from segments (`CampaignTarget` with contact status), bulk creation of activities and opportunities for targets, results (reach, contacted, opportunities, won revenue, cost per won deal). No email sending. | (marketing source attribution in the CRM overview only) | Seasonal demand in the forecasting module |
| 6 | **Reporting** | Pipeline analysis (by stage, team, rep, source, campaign), win/loss with lost reasons and won/lost ratio, expected-revenue forecast by close month (weighted and unweighted), activities per rep (done, overdue, planned by type), conversion rates (lead → opportunity → won by team, source, campaign), lapsed customers, target achievement. Every report exports to PDF and Excel. A CRM executive briefing: KPIs and charts, each with a headline and the four steps (what it shows, impact, recommendation, basis). | `sales/crm/performance/win_loss`, `…/performance/expected_revenue_report`, `…/performance/forecast_report` | Executive briefing (UC-54), exports (UC-28) |
| 7 | **ERP integration points** | `crm/integrations.py`: "New quotation" on an opportunity calls `sales.services.create_quotation`; near-expiry offer activities pick a lot from `inventory.services.near_expiry_lots`; purchase history and lapsed detection from `sales.services.customer_sales_summary`. Until the branches merge each falls back to a documented stub. | (quotation from an opportunity, in the CRM overview) | Customer offers of near-expiry batches, lapsed customers from sales history |

## Roles and visibility

The CRM uses the foundation roles and adds one: `marketing` (campaigns and
segments).

| Role | Sees | Can |
|---|---|---|
| `sales` | Leads of the teams they belong to, leads assigned to them, unassigned leads with no team; their own activities and routes; accounts | Create, qualify, convert, move, win/lose, merge own records; plan visits; log activities |
| `sales_manager` | Everything in the company's CRM | Plus: teams, targets, stages, assignment and scoring rules, activity types and plans, reassign |
| `marketing` | Leads, accounts, campaigns, segments, reports | Campaigns, segments, targets, campaign activities and leads |
| `management`, `gm` | Everything, read-mostly; reports and briefing | Read; export |
| `admin` | Configuration | Everything |

## Business rules (Settings → Business rules, module `crm`)

`crm_offer_followup_days` (5), `crm_lapsed_customer_days` (90),
`crm_lapsed_min_orders` (4), `crm_stale_opportunity_days` (21),
`crm_visit_interval_days` (30), `crm_score_hot` (70), `crm_score_warm` (40),
`crm_campaign_alert_days` (7).

## Build order (one commit and push per working feature)

1. This plan, notes and foundation requests.
2. App skeleton, product lines, teams, members, stages, targets (4).
3. Accounts and key people (1).
4. Leads and opportunities: entry, pipeline, stages and probability,
   lost/restore, conversion, scoring, assignment, duplicates and merge,
   CSV import (2).
5. Activities, plans, visit routes, calendar, reminders (3).
6. Campaigns and segments (5).
7. Reports, exports, CRM briefing (6).
8. Integration points (7).
9. Demo seed, smoke test for every screen and role, docs.

## Left out of phase 1

- Website, customer portal, web forms that create leads, live chat.
- Email marketing, mass mailing, incoming email aliases that create leads,
  email templates and sending.
- Paid lead mining or enrichment; predictive / AI lead scoring (scoring here
  is rule-based and explainable); AI analysis of the briefing.
- Gamification (challenges, badges).
- Quotations, sales orders and invoices themselves (the ERP owns them), and
  stock or lots (the CRM only reads them).
- VoIP, SMS and WhatsApp integrations; external calendar sync
  (Google/Outlook); map tiles and route optimisation services (routes are
  ordered by hand or by straight-line nearest neighbour).
- Recurring revenue (subscriptions) and multi-currency expected revenue
  (expected revenue is in the company currency).
- Partner/reseller assignment of leads.
- Arabic translations of the CRM strings (strings are plain English, ready
  for `makemessages`, as the foundation does).

## Design (redesign, December 2026)

The user found the screens hard to use and to navigate. The work is split:
the ERP chat builds the new shell and shared building blocks in `core/`
(menu groups, breadcrumbs, record page and list layouts, status steps,
command palette); the CRM adapts its own screens. Odoo stays a functional
reference only: no copied layouts, names or icons.

### Principles

1. **Today first.** A rep opens the CRM on a phone in a car or on a farm.
   The first screen answers "where do I go and what do I do now".
2. **One obvious next step.** Every record shows what should happen next and
   offers that as the one primary button. Other actions sit in a "More" menu.
3. **Two taps to log work.** From an account, a lead or a route stop: tap
   "Visit", "Call" or "Note", type the outcome, save. The account and lead are
   already filled in.
4. **Contact in one tap.** Wherever a phone number or a location exists, show
   Call, WhatsApp and Map links (plain links: no messaging integration).
5. **Everything about a customer on one page.** Purchases from the ERP,
   near-expiry lots it may buy, licences, open opportunities, activities.
6. **No dead ends.** Empty sections say what to do and offer the button.
   Filters apply as soon as they change; no separate Filter button.

### Step 1: CRM-specific (no shell changes needed)

| Screen | Change |
|---|---|
| My CRM | Today's route and today's and overdue activities come first (first on a phone). Each item shows the account, call/WhatsApp/map links, and Done / Log buttons. Figures and targets move below on a phone, to the side on a desktop. |
| Quick log (new) | `/crm/log/?kind=visit|call|note&partner=…&lead=…`: one text box, focused, plus an optional follow-up date. Saving records a done activity. |
| Visit route | Each stop: call/WhatsApp/map links, **Check in** (time, and the phone's position when the rep allows it; distance from the farm is shown), then **Visit report**. |
| Pipeline | Cards show the account, amount, close date, next activity and a flag when the close date or the next activity is overdue or no next step exists. Drag and drop, plus a keyboard alternative: focus a card and press ←/→, or use its "Move to" menu. Quick-add at the top of each stage. Filters: Mine / My team / All, salesperson, region, search, applied on change. Count, total and weighted total per stage. |
| Lead / opportunity | Stage as steps. A "Next step" panel always on top (the next planned activity, or buttons to plan one). The primary action follows the record: lead → **Qualify**; early opportunity without a next step → **Schedule visit**; opportunity with products and a customer but no quotation → **Create quotation** (through `sales.services.create_quotation`); opportunity with a quotation or late stage → **Mark won** (and Lost). Counters for quotations, orders and activities. Tabs: Overview, Activities, Timeline (activities and audited changes), Documents. |
| Account | Key facts strip (last order, 12-month revenue and orders, open pipeline, next planned visit). Tabs: Overview, Opportunities, Activities, Sales (ERP orders), Offers (near-expiry lots this customer may buy, each with "Offer" that opens a prefilled offer activity), Licences. |

### Step 2: after the shell's Phase 1 lands on `origin/ERP`

- Menu groups in `crm/hooks.py`: **Daily work** (My CRM, Pipeline, Leads,
  Opportunities, Accounts, Activities, Calendar, Visit routes, Campaigns),
  **Reports** (Reports, CRM briefing), **Configuration** (Segments, Sales
  teams, CRM settings). Use `exact=True` for My CRM.
- Move every CRM template onto the shared blocks: `page_title`,
  `page_status`, `page_actions`, `breadcrumbs`, `core/_status_steps.html`,
  `{% status_badge %}`, `core/_list_toolbar.html`, `core/_empty.html`, the
  record page and form layouts. The CRM's own versions from Step 1 are then
  removed.
- CRM search returns leads, opportunities and accounts for the command
  palette.
- Arabic: the CRM strings get translation tags and an Arabic catalogue in
  `crm/locale/`, so the screens can be checked in both languages.
- Before/after screenshots on desktop (1366×820) and phone (iPhone 13), in
  English and Arabic.
