# ERP plan (phase 1)

This plan covers the ERP half of the product: inventory, purchase, sales,
accounting, and reporting and administration. The parallel CRM branch builds
the CRM. Both build on the shared foundation (`core`, `contacts`,
`products`) described in [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md).

Sources:

- **Theis** (github.com/MostafaAZ/Theis): the Django prototype and its SRS,
  written for one importer. This plan reuses its logic and generalises it.
  Nothing is tied to one company, role list, market, currency or price rule.
  Thresholds become business rules (`core.rules`), markets come from
  `Country`, money uses the company currency, and roles come from the
  registry.
- **Odoo 20 application documentation**: used only as a checklist of what a
  complete ERP covers. No code, text, names, branding or screen designs are
  taken from it. The "Odoo docs" column gives the documentation section each
  feature answers to, so coverage can be checked.

Build order and commits: one module at a time, in the order below. Each module
is committed and pushed once its tests pass.

## Apps

| App | Contents | Menu key (order) |
|---|---|---|
| `inventory` | Warehouses, locations, lots, stock, transfers, QA, counts, scrap, expiry, traceability, recalls, valuation, landed costs | `inventory` (50) |
| `purchase` | Vendor price lists, RFQs, purchase orders, import details, purchase analysis | `purchase` (40) |
| `planning` | Theis module 5: sales-history import, demand forecast, purchase plan | `purchase` (40), shared section |
| `sales` | Pricelists, customer terms, quotations, sales orders, deliveries, returns, the CRM service functions | `sales` (30) |
| `accounting` | Chart of accounts, journals, taxes, invoices and bills, payments, reconciliation, bank statements, currencies, reports, lock dates | `accounting` (60) |
| `reporting` | Analytics, executive briefing, AI analysis, PDF and Excel export | `reporting` (80) |

Cross-app links run one way where possible: purchase and sales depend on
inventory, and accounting listens to stock valuation through a signal
(`inventory.signals.stock_valued`). The inventory app works without
accounting installed. Invoices live in `accounting`. That app is therefore
created in step 2, with the models vendor bills need. Its screens, payments,
reconciliation and reports are completed in step 4.

## 1. Inventory

Odoo docs (`inventory_and_mrp/inventory/…`): *Product management > Product
tracking* (lot numbers, expiration dates); *Warehouses and storage > Inventory
management* (warehouses, locations, operation types, inventory adjustments,
cycle counts, scrap inventory); *Warehouses and storage > Reporting* (stock,
detailed stock, moves history, moves analysis); *Shipping and receiving >
Inbound and outbound flows* (two-step receipt, putaway rules, storage
categories), *Reservation methods*, *Removal strategies* (FEFO); *Inventory
valuation* (valuation of stock movements, landed costs, valuation by lots,
scrapped goods). Quality checks on receipt are our own design, because the
Quality app is outside the requested checklist.

Theis reuse: `inventory/models.py` (Batch → `Lot` + `Quant`), `inventory/services.py`
(`record_inspection`, `receive_batch`, `transfer_stock`, `eligible_batches`,
`fefo_allocate`, the count workflow `schedule_count` / `start_count` /
`submit_count` / `reconcile_count` / `decide_adjustment` / `close_count`,
`evaluate_batch`, `run_expiry_scan`, `record_offer`, `projected_unsold`,
`request_write_off` / `approve_write_off` / `record_disposal`,
`storage_compatible`). Use cases UC-04 to UC-16 and UC-21, UC-22.

| Feature | Design |
|---|---|
| Warehouses and locations | `Warehouse` (code, address), `Location` tree with a usage (view, internal, vendor, customer, inventory loss, scrap, transit), a storage condition (ambient, cool, refrigerated, frozen), capacity, and flags for **quarantine** and **cold chain**. Each warehouse is created with Stock, Cold room, Quarantine (QA hold), Returns and Scrap locations. Virtual Vendor, Customer and Inventory-loss locations exist per company. |
| Storage rules | Theis `storage_compatible`: refrigerated and frozen stock only goes to a location with the same condition. Ambient stock goes anywhere but frozen. Enforced on every move into an internal location. |
| Lots (mandatory) | `Lot` per product: lot number, manufacture date, expiry date, QA status (quarantine, released, rejected, recalled), origin. A lot-tracked product cannot move without a lot. An expiry-tracked lot cannot exist without an expiry date. Expiry is checked against manufacture date and receipt date (Theis FR-08). |
| Stock | `Quant` (product, lot, location, quantity, reserved quantity). Stock is never merged across lots (FR-12). |
| Transfers | `Picking` (receipt, delivery, internal, return in, return out) with `StockMove` (demand) and `MoveLine` (lot, from, to, quantity done). States: draft, waiting, ready, done, cancelled. Every validated move line updates quants and writes the move history (FR-17). |
| Two-step receipt with QA | Receipts land in the warehouse's Quarantine location. A `QualityCheck` per received lot records received, approved and rejected quantities and the reason (FR-07). Shelf life at receipt is compared with the product's minimum on receipt (FR-09) and flagged. **Release** moves the approved quantity from Quarantine to the putaway location (cold room for cold-chain products). Rejected quantities go to scrap or a return to the vendor. Stock in quarantine is never reservable. |
| FEFO removal and reservation | Reservation picks lots by earliest expiry, skipping lots that are in quarantine, recalled, expired, under count, or below the minimum sellable shelf life. The minimum comes from the product, else from the `min_sellable_days` rule (FR-14, UC-09). An optional customer limits the choice to lots that pass `product.sale_blockers`. |
| Cycle counts | `StockCount` (full or cycle, by warehouse, location, category or lots), assigned to a counter. Movements of counted lots are frozen (FR-19). The count sheet is blind (FR-20). Variance is computed in units and value. Lines within `count_tolerance_pct` post at once. Flagged lines need a reason code or a recount. Adjustments at or above `count_approval_value` wait for General Manager approval (FR-21 to FR-23). Count accuracy is recorded. |
| Scrap and write-off | `Scrap` request (lot, quantity, reason code, disposal method). It needs **two approvals**, General Manager and QA, in either order (FR-38). The stock is blocked while pending. Once approved it moves to the Scrap location and is valued. Disposal date, cost and certificate are recorded afterwards (FR-39). |
| Expiry monitoring | Daily job `run_expiry_scan`. Lots inside `near_expiry_days` (configurable alert window) are flagged near expiry, and alerts go to Inventory and Sales. If nobody acts within `near_expiry_escalation_days`, the alert escalates to the General Manager (FR-24 to FR-26). Expired lots are blocked from sale (FR-37). Lots below the minimum sellable shelf life drop out of FEFO. |
| Near-expiry route (internal) | Theis UC-15: record an offer of a near-expiry lot to an existing customer (customer, quantity, outcome), with average monthly sales and the projected unsold quantity at expiry (FR-27, FR-28). If unsold, the lot goes to a write-off request. **No clearance listing, no website and no 65–70 % price band.** |
| Traceability | Forward: for a lot, every move and every customer delivery. Backward: the receipt, vendor, purchase order and QA check it came from. |
| Recalls | `Recall` on one or more lots (reason, authority reference). Lots are blocked at once, a quarantine transfer is proposed for stock on hand, and the list of customers who received the lots (with quantities and delivery references) can be exported. Customer returns can be linked to the recall. |
| Valuation | Perpetual. Each costing method is set per product category (`fifo` or `average`, additive field on `products.ProductCategory`). `ValuationLayer` on every move in or out of the company's internal stock. FIFO consumes the oldest remaining layers. Average updates the running average on receipt. Layers carry quantity, unit cost and value in the company currency. |
| Landed costs | `LandedCost` (freight, insurance, customs duty, clearance) on one or more receipts, split by quantity, value, weight or equally. The share still in stock is added to the receipts' remaining layers. The share already sold goes to cost of goods sold. |
| Reports | Stock on hand (by product, lot, location, warehouse, with value), moves history, stock ageing (by receipt date, in bands), near-expiry and expired stock, valuation at a date, count accuracy. Excel export on each. |

Business rules (per company): `near_expiry_days` (180), `near_expiry_escalation_days` (14),
`min_sellable_days` (30, fallback when the product has none),
`min_receipt_shelf_life_pct` (60, fallback for the minimum on receipt as a % of typical shelf
life), `count_tolerance_pct` (2), `count_approval_value` (10,000 in the company currency),
`scrap_value_notify_management` (50,000; write-offs at or above it are also reported to management).

## 2. Purchase (and planning)

Odoo docs (`inventory_and_mrp/purchase/…`): *Products* (import vendor
pricelist); *Manage deals* (requests for quotation, control policies, manage
vendor bills; blanket orders, call for tenders and purchase templates not
built); *Advanced* (suggest quantities based on historical demand, purchase
analysis report, vendor costs report). *Inventory > Warehouses and storage >
Replenishment* (lead times) is the checklist for the forecast and plan.
Approved purchase plans replace reordering rules, as Theis requires.

Theis reuse: `planning/` (models, `forecasting.py` Holt-Winters and moving average,
`services.py` import, forecast, `usable_stock`, `plan_line_figures`, `build_plan`,
`override_line`, `submit_plan`, `decide_plan`), `inventory.services.create_purchase_order`
and `purchase_orders_from_plan`. Use cases UC-23 to UC-26.

| Feature | Design |
|---|---|
| Vendor price lists | `VendorPrice`: vendor, product, vendor's code, price, currency, **MOQ**, **lead time (days)**, validity dates, priority. The best valid line fills RFQ prices. |
| RFQ → PO | `PurchaseOrder`, states: RFQ, sent, to approve, purchase order, done, cancelled. Lines carry product, quantity, unit, price, taxes and expected date. Confirmation checks the MOQ (warning plus override reason) and the vendor's registration documents. Above `po_approval_value` the order waits for General Manager approval. |
| Import details | On the PO: import permit number and expiry, country of origin, incoterm, port of loading and of entry, shipping mode, currency and expected arrival. The receipt copies the origin to the lots. |
| Receipts | Confirming creates a two-step receipt (vendor → quarantine → stock after QA, see inventory). Received quantities flow back to the PO lines. Backorders are supported. |
| Vendor bills | Created from the PO (billed vs received control: by default bill what was received). Three-way match status per PO: nothing to bill, waiting bills, fully billed. Price differences against the receipt valuation are posted to a price-difference account. |
| Demand forecast (Theis module 5) | Import sales history (CSV/Excel, region names normalised through `Region.aliases`), plus this ERP's own posted sales. Forecast per product and region: Holt-Winters with ≥ 24 months of history, a 6-month moving average with ≥ 6, else a manual estimate. Back-tested MAPE, flagged low-confidence above `mape_low_confidence_pct`. |
| Purchase plan | Recommended quantity = demand over (lead time + coverage) + safety stock − usable stock (FEFO sell-down, excluding stock that reaches near-expiry first) − open POs. Rounded up to the vendor MOQ. **MOQ-surplus preview** in units and value, plus the projected quantity left at expiry. Overrides need a reason. Line-by-line General Manager approval (approve, return, reject). An approved plan creates draft RFQs grouped by vendor. |
| Purchase analysis | Spend by vendor, product, category and month. On-time receipt rate, average lead time actual vs promised, rejection rate at QA, price trend per product. Excel export. |

Rules: `po_approval_value` (250,000), `coverage_months` (3), `safety_stock_days` (30),
`mape_low_confidence_pct` (30), `forecast_horizon_months` (6).

## 3. Sales

Odoo docs (`sales/sales/…`): *Sales quotations* (create quotations,
margins, quotation deadlines, deliveries and invoices to different addresses;
templates, optional products, online signature and payment not built);
*Invoicing method* (invoicing policies: delivered quantities; pro-forma);
*Products & prices* (pricelists, foreign currencies, discounts, returns and
refunds). *Accounting > Customer invoices > Payment terms and installment
plans* for payment terms. Credit limits follow the same chapter's checklist.

Theis reuse: `dispatch_field_order` and FEFO allocation, the packing slip
(`commerce/documents.py`, adapted to delivery notes), the returns workflow logic
of `commerce/orders.py` (`receive_return`, `inspect_return`, `issue_credit_note`)
for internal use only, with no platform and no buyer screens. Use cases UC-08,
UC-09, UC-50 to UC-53 (internal parts).

| Feature | Design |
|---|---|
| Customer terms | `CustomerTerms` (sales app, one per partner): pricelist, payment term, credit limit, credit hold. Kept in `sales`, so `contacts` is not changed. |
| Pricelists | `Pricelist` (currency) with `PricelistItem`: product or category or all, minimum quantity, validity dates, and a fixed price, a % discount, or a formula on list price (discount % + surcharge). The most specific item wins. |
| Quotation → SO | `SalesOrder`, states: quotation, sent, sales order, done, cancelled. Lines carry product, quantity, unit price, discount %, taxes, and lot preference (optional). The number comes from `Sequence`. |
| Animal-health checks at confirmation | For each line: `product.sale_blockers(customer)` (registration in the customer's country, valid licence, cold-chain capability); **enough shelf life**, meaning enough FEFO-eligible stock with at least the product's minimum shelf life at sale (or the shelf life the customer asks for); **credit limit**, meaning open receivables plus open orders plus this order must stay within the limit, and the customer must not be on credit hold. Blockers stop confirmation. A Sales Manager can override the credit and stock checks with a reason. Regulatory blocks cannot be overridden. All of it is audited. |
| Delivery | Confirmation creates a delivery picking with FEFO reservation. The **delivery note** (PDF) shows lot numbers and expiry dates. A cold-chain packing check must be ticked before a cold-chain delivery is validated. |
| Invoice | Invoices are based on delivered quantities. The invoice lists the lots and expiry dates delivered for each line (PDF). |
| Returns | A return picking from a delivery lands in the Returns/Quarantine location. QA inspects: restock (back to sellable stock) or scrap (write-off request). The credit note is created from the return for the returned quantities. A return can be linked to a recall. |
| CRM service | `sales.services.create_quotation(...)` and `customer_sales_summary(...)`, with the exact signatures in `docs/ARCHITECTURE.md`. `inventory.services.near_expiry_lots(...)` likewise. |
| Sales analysis | Revenue, quantity and margin by customer, product, category, region and salesperson, by month. Excel export. |

Rules: `quotation_validity_days` (30), `credit_override_roles` is a role list
in code (sales_manager, gm), not a numeric rule.

## 4. Accounting

Odoo docs (`finance/accounting/…`): *Get started* (chart of accounts,
journals, multi-currency system, inventory valuation); *Taxes* (tax
computation, withholding taxes; fiscal positions and cash-basis taxes not
built); *Customer invoices* (payment terms and installment plans, credit notes
and refunds, invoice sequence, incoterms; electronic invoicing documented
only); *Vendor bills* (bill sequence); *Payments* (follow-up on invoices);
*Bank and cash accounts* (transactions, bank reconciliation, reconciliation
models, foreign-currency bank accounts); *Reporting* (tax return / VAT report,
year-end closing with lock dates). Odoo *Essentials* (search, filter and
group; export and import data; activities) is the checklist for the shared
list screens and exports.

Theis reuse: very little, since Theis left accounting to an external system. Credit notes
reuse the `issue_credit_note` idea.

| Feature | Design |
|---|---|
| Chart templates | Declared in code (`accounting/charts/`): **generic** and **Egypt** (Egyptian VAT 14 %, schedule tax on selected goods, withholding tax 1 % on purchases). Installing a template creates accounts, tax groups, taxes, journals and default accounts for a company. |
| Accounts | `Account` (code, name, type, reconcilable, currency, deprecated). Types: receivable, payable, bank and cash, current assets, non-current assets, prepayments, current liabilities, non-current liabilities, equity, current-year earnings, income, other income, cost of revenue, expense, depreciation. |
| Journals | `Journal` (sales, purchase, bank, cash, miscellaneous), default account, currency, sequence. |
| Taxes | `Tax` (percent or fixed, sale or purchase, included in price or not, account, tax group, report line). Taxes compute per line with rounding per line. |
| Journal entries | `JournalEntry` (number, date, journal, reference, partner, state draft or posted or cancelled) and `JournalItem` (account, partner, label, debit, credit in company currency, amount in foreign currency, currency, residuals, matching). A posted entry must balance (Σ debit = Σ credit) and cannot be edited, only reversed. |
| Invoices and bills | `Invoice` (customer invoice, customer credit note, vendor bill, vendor refund), lines with product, account, quantity, price, discount and taxes. Posting creates the journal entry. Due dates come from the payment term. Payment state: not paid, partial, paid, reversed. |
| Payments | `Payment` (in or out, partner, amount, currency, journal, date) posts an entry, then is matched to invoices. |
| Reconciliation | `Reconciliation` matches debit and credit items of one reconcilable account and partner, partially or fully. When the matched items are in a foreign currency with different rates, an **exchange difference** entry is posted to the exchange gain or loss account. |
| Bank | Import bank statements (CSV, with column mapping). Reconcile each line with an open invoice or payment, or with a counterpart account (fees, interest). Suggestions match by amount and reference. |
| Multi-currency | Invoices, bills and payments in any active currency. Company amounts are converted at the rate of the document date (`core.services.exchange_rate`). Unrealised gains and losses are not revalued in phase 1. |
| Automatic entries | Customer invoice → receivable / revenue / VAT. Vendor bill → stock interim (for stock products) or expense / VAT / payable. Receipt valuation → stock / stock interim. Delivery → cost of goods sold / stock. Scrap → write-off expense / stock. Count adjustment → inventory loss or gain / stock. Landed cost → stock (and COGS share) / the landed-cost account. |
| Reports | Trial balance, general ledger, P&L, balance sheet, aged receivables and payables (buckets 0–30–60–90–120+), partner ledger, VAT report. PDF and Excel. |
| Period lock | Per company: a lock date for everyone, plus a stricter lock for non-advisers. Posting, cancelling or reversing into a locked period is refused. |
| Egyptian e-invoicing (ETA) | **Documented, not built.** See `docs/erp/NOTES.md`. |

## 5. Reporting and administration

Theis reuse: `analytics/services.py` and `analytics/story.py` (value at risk,
stock ageing, sell-through, days of cover, forecast accuracy, write-off value,
storytelling charts with a finding as the title), `analytics/ai.py` (optional
AI analysis that explains and suggests, and decides nothing),
`analytics/exports.py` (PDF and Excel with charts and analysis),
`core/reminders.py` generators (the foundation already has the engine). Use cases UC-27, UC-28,
UC-54 to UC-57.

| Feature | Design |
|---|---|
| Analytics | Dashboards: inventory health (value at risk, stock ageing, days to expiry), sales performance (sell-through, days of cover, by region and customer), forecast accuracy (MAPE, bias), write-off and scrap value, count accuracy, receivables. |
| Executive briefing | For management and the General Manager: KPIs and charts whose titles state the finding, with a short analysis per reader. Optional AI analysis through the Anthropic API when a key is configured. It never decides anything. |
| Reminders | Generators for purchase plan due, forecast stale, near-expiry lots without action, counts due, quarantine waiting for QA, overdue receivables, deliveries late, bills to pay. |
| Exports | Every report exports to Excel. The briefing, statements and documents also export to PDF. |
| Access | Every screen uses `role_required`. A smoke test renders every menu page for every role. |
| Languages | English and Arabic. Templates use Django's i18n tags. `locale/ar` holds the ERP strings. Product and partner Arabic names are shown in Arabic mode. |
| Multi-company | Every record is company-owned and filtered by `request.company`. The demo seeds one company, and tests cover isolation. |
| Audit | Every create, change, approval, stock and money movement calls `core.services.audit`. |

## Demo data

`seed_demo` hooks per app, all fictional: the foundation's demo company
("Nile Delta Animal Health (Demo)") gets warehouses in Cairo and Alexandria
with cold rooms and quarantine, lots of vaccines (cold chain), antibiotics and
feed additives with spread expiry dates (some near expiry, one expired),
vendor price lists for the foreign suppliers (Germany, Spain, China) in EUR,
USD and CNY, 24 months of sales history, purchase orders in several states,
sales orders, invoices and payments, an Egyptian chart of accounts and VAT.

## Left out of phase 1

From Theis: modules 8–11 (B2B platform, buyer registration and verification,
clearance catalogue, clearance listings and publishing, platform orders,
payments and returns as buyer-facing features) and the 65–70 % clearance price
band. The near-expiry alert and the internal route (offer to existing
customers, then write-off) stay, without a "publish to website" step.

From Odoo's checklist: manufacturing, point of sale, HR and payroll, expenses,
projects, website and eCommerce, subscriptions, rental, carrier integrations,
barcode hardware. Also not built in phase 1: quotation templates and optional
products, online signature and payment, blanket orders and purchase agreements,
dropshipping, consignment, packages and pallets, serial numbers (only lots are
used), batch payments, cash rounding, assets and deferred revenue, budgets,
analytic accounting, unrealised exchange revaluation, Egyptian e-invoicing (ETA).
