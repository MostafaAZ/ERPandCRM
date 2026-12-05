# ERP notes: decisions and what the CRM needs to know

Newest decisions at the bottom of each section.

## For the CRM branch

- **Integration functions.** These are implemented with the exact signatures in
  `docs/ARCHITECTURE.md`:
  - `sales.services.create_quotation(*, company, customer, lines, user, origin="", note="")`
  - `sales.services.customer_sales_summary(company, customer)`
  - `inventory.services.near_expiry_lots(company, product=None, customer=None)`

  Implemented on the ERP branch with these signatures (behaviour described in
  `docs/ARCHITECTURE.md`). Any change will be recorded here.
- **Foundation changes (additive only).** Each one is listed here as it is made:
  - `products.ProductCategory.cost_method` (`fifo` or `average`, default `fifo`) for stock valuation.
  - `core/tables.py` and `core/templates/core/table.html`: a generic list screen
    (`table_view` with `Col` and `Filter`): filters, search, totals, paging and
    Excel/PDF export from the same columns. The CRM may use it.
  - `core/exports.py`: `excel_response` and `pdf_response` for any report.
- **Near-expiry lots** (`inventory.services.near_expiry_lots`) returns only lots
  that are in stock, not blocked or recalled, inside the `near_expiry_days`
  window and still above the product's minimum sellable shelf life. With a
  customer it also drops lots that fail `Product.sale_blockers` for that
  customer (licence, registration, cold chain, shelf life).
- **Foundation change:** `inventory.StockMove.purchase_line` (nullable) links
  receipt moves to purchase order lines.
- **Invoice signal** (`accounting/signals.py`): `invoice_changed(invoice)` after
  an invoice is created, posted, cancelled or edited. Purchase uses it to keep
  billed quantities up to date; sales will do the same.
- **Foundation change:** `inventory.StockMove.sale_line` (nullable) links
  delivery moves to sales order lines.
- **Sales reps' visibility:** a user whose only sales role is `sales` sees the
  orders they created or own, plus orders of customers they are salesperson
  for or in their regions (`User.regions`). `sales.views.visible_orders(request)`
  applies it; the CRM may reuse it.
- **Stock signals** (`inventory/signals.py`): `picking_done(picking)` after a
  transfer is validated; `stock_valued(layer, move, kind)` after a valuation
  layer is created. The CRM should not need them.
- **Menu sections the ERP uses:** `sales` (30), `purchase` (40), `inventory` (50),
  `accounting` (60), `reporting` (80). The CRM may add items to `sales` with the same key.
- **Foundation changes (reporting step):** `FoundationTestCase.assert_nav_pages_render`
  takes `language="ar"` to run the screens in Arabic; `table_view` orders an
  unordered list by newest first so pages are stable.
- **Translations:** templates use `{% translate %}`; the shared catalog is
  `locale/ar/LC_MESSAGES/django.po`. Run `makemessages -l ar` (core's version
  collects table and menu labels too), translate, then `compilemessages`.
- **Customer commercial terms** (pricelist, payment term, credit limit, credit
  hold) live in `sales.CustomerTerms`, not on `contacts.Partner`.

## Decisions

1. **Stock model.** Lots, quants (product, lot, location) and moves between
   locations, including virtual ones (vendor, customer, inventory loss, scrap).
   Every stock change is a validated move line, so the moves history is complete
   and traceability works both ways. This replaces Theis's Batch and BatchStock,
   but keeps its rules.
2. **QA on receipt is a two-step receipt.** Goods land in the warehouse's
   Quarantine location, QA records approved and rejected quantities per lot, and
   release moves the approved stock to sellable storage. Quarantine stock is
   never reserved.
3. **Write-offs.** Theis's write-off and Odoo's scrap are one `Scrap` record
   with dual approval (General Manager and QA) and disposal details.
4. **No clearance price band, no listings.** The near-expiry route is: alert,
   offer to existing customers, then write-off request.
5. **Invoices live in `accounting`.** That app is created in the purchase step,
   because vendor bills need it. Its screens and reports are finished in the
   accounting step.
6. **Stock accounting is perpetual, Anglo-Saxon style** (with a
   stock interim account). Receipts post stock against "stock received not
   billed". Bills clear that account. Deliveries post cost of goods sold at
   once. Inventory never imports accounting: accounting listens to
   `inventory.signals.stock_valued`.
7. **Costing method per product category** (FIFO or average). FIFO uses
   receipt order, not lot expiry, because cost follows purchase history while
   picking follows FEFO.

8. **Deliveries reserve FEFO; other moves do not.** Only stock in a sellable
   location, not frozen by a count, from a lot that is not blocked or recalled,
   with at least the minimum sellable shelf life, is reserved for customers.
   Internal moves, returns to vendors and write-offs may take any internal
   stock, quarantine included.
9. **A count freezes the counted quants** from the start of the count until it
   closes. Its own adjustments lift the freeze for the line they post.
10. **A partly available transfer is "Ready".** It can ship what is reserved;
    validating it creates a backorder for the rest unless the user says no.
11. **Landed costs** are split over the receipt moves by quantity, value or
    equally. The share of goods still in stock raises their remaining value; the
    share already delivered is recorded as a separate negative layer and sent to
    accounting as cost of goods sold (`stock_valued` with `kind="landed_cost"`,
    `in_stock` and `sold`).
12. **The "count due" reminder** only appears for a company that holds stock.

13. **Accounting core is created before purchase.** It holds the chart of
    accounts (templates in `accounting/charts.py`, our own numbering; Egypt with
    14% VAT first), journals, taxes, payment terms, journal entries, invoices,
    bills, credit notes and payments. Stock valuation layers post entries
    automatically through `stock_valued`: receipt Dr stock / Cr goods received
    not billed; delivery Dr cost of sales / Cr stock; count differences and
    write-offs to their own cost-of-sales accounts; landed costs Dr stock (and
    cost of sales for the share already sold) / Cr landed costs to allocate.
14. **Vendor bills for stock products** post to "goods received not billed" at
    the receipt cost (`InvoiceLine.expected_cost`); any difference with the bill
    price goes to purchase price differences.
15. **Foreign-currency matching** is on the currency amount. When the two sides
    were booked at different rates, the difference is posted at once to
    exchange gains or losses.
16. **Imports carry no purchase VAT on the order.** When the vendor is in
    another country, purchase lines get no default tax: VAT on imports is paid
    at customs and booked separately. Local purchases take the default purchase tax.
17. **Purchase approval.** Orders worth `po_approval_value` (default 250,000, in
    company currency, with taxes) or more wait for the General Manager or
    management. Nobody approves their own order.
18. **Blocking checks before a purchase order is confirmed:** an import needs an
    import permit number, and the permit must not expire before the goods are
    expected; every regulated product must be
    registered in the company's country. Other issues, such as an order below
    the vendor's minimum, are warnings only.
19. **Planning (Theis module 5) sits in the Purchase menu.** Demand is imported
    history plus the ERP's own deliveries, less customer returns, by the
    customer's region. Seasonal smoothing needs 24 months of history, a
    moving average needs 6, and anything less needs a manual estimate with a reason.
20. **Purchase plan figures.** Demand covers the vendor's lead time plus
    `coverage_months`, plus `safety_stock_days` of average demand. From that, the
    plan deducts usable stock and confirmed open orders. Usable stock is lots
    that are not blocked and that sell, at the forecast rate and earliest
    expiry first, before they reach near expiry. The result is rounded up to
    the vendor's MOQ and order multiple. The plan shows the surplus and the
    quantity projected to be left when the order expires. A changed quantity
    needs a reason. The GM approves, sends back or rejects each line, and approved
    lines become one RFQ per vendor.
21. **Sale checks.** Some problems block confirmation, with no override: the
    customer's licence, the product's registration in the customer's country,
    cold-chain capability, credit hold, and the shelf life of a lot chosen on
    the line. The shelf life required is the larger of the product's minimum
    and the customer's (`CustomerTerms.min_shelf_life_days`), and deliveries
    reserve FEFO with that minimum. Stock short of it is a warning: the rest
    waits on the delivery.
22. **Sales approvals.** A line priced more than `sales_discount_approval_pct`
    (default 10%) below the price list needs the sales manager or GM. Going
    over the credit limit needs finance or the GM. The credit check counts the
    receivable plus confirmed, uninvoiced orders plus this order. Whoever
    approves must cover every reason, and nobody approves their own order.
23. **Invoicing policy.** Goods are invoiced on delivered quantities and services
    on ordered quantities. Each invoice line carries the lots and expiry dates
    delivered (`InvoiceLine.lot_info`); delivery notes print them too.
24. **Customer returns.** Returns start from a done delivery (inventory return
    screen). The goods arrive in quarantine and QA inspects them as for any
    receipt. When the return is validated, the delivered quantity goes down,
    and returned goods that were already invoiced get a draft credit note
    against the posted invoice. Finance checks and validates it. The credit
    does not depend on the QA outcome. Returns are internal only (no customer
    portal in phase 1).
25. **Fiscal year = calendar year.** Reports need no closing entry. Income and
    expense accounts start each year at zero, and the balance sheet shows
    earlier years' results as retained earnings next to this year's result.
    A configurable fiscal year and a year-end closing entry can be added later.
26. **Aged balances use today's open amounts.** Items are grouped by days past
    due at the chosen date. Ageing "as it stood" on a past date (rebuilt from
    matching history) is not built.
27. **Bank reconciliation matches bank-account lines, not invoices.** Payments
    post straight to the bank account. A statement line is matched to the
    posted bank items it represents (`JournalItem.statement_line`), or it
    pays open invoices (recording the payment), or it is booked to another
    account such as bank charges. Undoing a booked line reverses its entry.
    Re-importing the same lines is ignored.
28. **Tax report** sums posted tax lines and their bases per tax for a period
    (the figures for the Egyptian VAT return). Filing and the ETA link are
    not built (see below).

29. **Reporting is computed live** from the ERP's records, with no stored
    snapshots: executive briefing, stock health, write-offs and recovery, each
    with Excel and PDF export. Value at risk is stock at cost in lots that are
    expired or inside `near_expiry_days`; "projected unsold" is the part that
    will not sell before the minimum sellable shelf life at the 12-month sales
    rate, earliest expiry first. Sell-through = sold ÷ (sold + on hand) for the
    period; days of cover = on hand ÷ average daily sales over the period.
    Recovered value = accepted near-expiry offers at cost; recovered share =
    recovered ÷ (recovered + written off). Forecast accuracy = 100 − weighted
    error of the latest forecast for each complete month.
30. **Built-in analysis first, AI optional.** Each dashboard has a rule-based
    analysis (summary, findings, impact, recommendations with their basis,
    risks) for the Chief Executive, Finance or General Manager view. With an
    Anthropic API key (`ANTHROPIC_API_KEY` or `anthropic_api_key.txt`, never
    committed), management, the GM and finance can ask Claude for a deeper
    analysis of the same figures, in English or Arabic. Claude gets KPIs, chart
    series and product/lot tables only, no customer names. Answers are cached
    six hours and every request is audited.
31. **Demo stock entries carry the transfer's date.** The inventory demo
    back-dates its transfers; the late accounting seed gives their stock
    journal entries the same date so the period P&L is right.

32. **Arabic.** Every screen switches to a right-to-left layout. The shell is
    translated through Django's catalog in `locale/ar` (compiled `.mo`
    committed): menus, list titles, columns, filters, buttons and the
    reporting pages. `python manage.py makemessages -l ar` also collects the
    labels of `Col`, `Filter`, `NavItem`, `register_nav`, `table_view` and
    `Kpi` (core's override). Form labels, detail pages and the built-in
    analysis text are still English; the AI analysis is written in Arabic
    when the user reads the system in Arabic. The CRM adds its strings to the
    same catalog with the same commands.

33. **Design system, phase 1 (shell and building blocks).** See
    `docs/DESIGN.md`. The sidebar is a module switcher: it lists modules, and
    on a module's page shows only that module's pages, grouped as daily work,
    *Reports*, then *Configuration* (collapsed). `NavItem` gained
    `group` (`""`, `"reports"`, `"config"`) and `exact`; only the page with the
    longest matching URL is active (CRM request 6). Breadcrumbs come from the
    active menu page; a view overrides them with `breadcrumbs`. A command
    palette (Ctrl+K, ⌘K, `/` or the search box) jumps to pages the user's
    roles allow, to records through the `register_search` hooks and to the
    last ten records the user opened (`core.RecentItem`, stored by the company
    middleware for any record page whose path ends in a number). Lists sort
    by column, apply filters at once, show chips and a result count, and the
    whole row opens the record. Statuses use one five-colour scale
    (`core.status`). The two duplicate Reporting entries (Financial reports,
    Forecast accuracy) were removed; both stay in Accounting and Purchase.
    `NAV_SECTIONS` / `NAV_HIDE` filter modules as before.

## Later items (documented, not built)

- **Egyptian e-invoicing (ETA).** The Egyptian Tax Authority's e-invoice and
  e-receipt systems need: a signed JSON document per invoice (issuer and
  receiver tax IDs, activity code, item codes in the GS1 or EGS coding,
  taxes by ETA tax type), a USB-token or HSM signature, OAuth client
  credentials per company, submission, status polling and cancellation
  windows. Plan: an `eta` app with per-company credentials, item-code mapping
  on products, a submission queue from posted invoices and credit notes, and
  status shown on the invoice. The invoice model already holds the tax ID,
  the per-line taxes and a sequence the ETA can reference.
