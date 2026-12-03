# ERP notes: decisions and what the CRM needs to know

Newest decisions at the bottom of each section.

## For the CRM branch

- **Integration functions.** These are implemented with the exact signatures in
  `docs/ARCHITECTURE.md`:
  - `sales.services.create_quotation(*, company, customer, lines, user, origin="", note="")`
  - `sales.services.customer_sales_summary(company, customer)`
  - `inventory.services.near_expiry_lots(company, product=None, customer=None)`

  Any change will be recorded here.
- **Foundation changes (additive only).** Each one is listed here as it is made:
  - `products.ProductCategory.cost_method` (`fifo` or `average`, default `fifo`) for stock valuation.
- **Menu sections the ERP uses:** `sales` (30), `purchase` (40), `inventory` (50),
  `accounting` (60), `reporting` (80). The CRM may add items to `sales` with the same key.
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
