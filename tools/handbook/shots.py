"""Shot list for the user handbook: chapters, figures, who is logged in, where."""
import json, sys

CH = []          # (key, title, intro)
S = []           # shots


def ch(key, title, intro):
    CH.append({"key": key, "title": title, "intro": intro})


def shot(user, url, title, desc, app="erp", phone=False, full=False, action=None, steps=None):
    S.append({"ch": CH[-1]["key"], "user": user, "url": url, "title": title, "desc": desc,
              "app": app, "phone": phone, "full": full, "action": action, "steps": steps or []})


# ---------------------------------------------------------------------------
ch("start", "Getting started",
   "How to open the two apps, log in, find your way around and get help from the system. "
   "Everything in this chapter is the same for every user.")
shot(None, "/login/", "Log-in page",
     "The first screen of ERP System and CRM System. Enter your work email and password. "
     "The language button (top right) switches between English and Arabic before you log in.")
shot(None, "/login/", "Second step: the 6-digit code",
     "After the password, the system asks for a 6-digit code. In the demo the code is shown "
     "on screen; in real use it is emailed to the user. After too many wrong attempts the "
     "account is locked and the System Administrator must unlock it.", action="login2fa")
shot("admin", "/", "Home page (ERP System)",
     "Opens after log-in. Top: a tile for every module you may use, with the number of items "
     "waiting for you. Below: <b>Your tasks</b> (each line opens the list behind it), "
     "<b>Recently viewed</b> records, <b>Latest alerts</b> and the data-based "
     "<b>Reminders</b>.", full=True)
shot("admin", "/inventory/", "Inside a module: the grouped menu",
     "Clicking a module in the left menu shows only that module's pages: daily work first, then "
     "<b>Reports</b>, then <b>Configuration</b> (folded). <b>All modules</b> goes back to the "
     "module list. The breadcrumb above the title shows where you are.")
shot("admin", "/", "Quick search (Ctrl+K)",
     "Press <b>Ctrl+K</b> (or click the search box, or press /) anywhere. Type part of a page "
     "name, a customer, a product, an order number or a lot. Use the arrow keys and Enter to "
     "jump. It only shows pages and records you are allowed to open.", action="palette")
shot("admin", "/", "Notifications",
     "The bell shows messages addressed to you (an approval waiting, an order confirmed, a lot "
     "in quarantine...). Each one links to the record. <b>See all</b> opens the full list.",
     action="bell")
shot("gm", "/reminders/", "Reminders",
     "Reminders are created by the system from the data every day. Each one explains what the "
     "data shows, the impact, what to do and why, with a button to the right screen. "
     "Who sees a reminder depends on its role, and some go to one person only.", full=True)
shot("admin", "/", "Your account menu",
     "Your name and role(s), top right. <b>My profile</b> changes your name, language and "
     "password. <b>Log out</b> ends the session.", action="usermenu")
shot("admin", "/", "Arabic layout",
     "The same home page in Arabic. The whole layout flips right-to-left. Some newer screens "
     "are still partly in English (see the CRM chapter).", action="arabic")
shot("admin", "/", "CRM System home", "The CRM System launcher shows the same home page "
     "with only Contacts, CRM and Products (plus Settings for administrators). It runs on its "
     "own address (port 8001) and its own log-in, so one person can be logged in to both "
     "at once.", app="crm")

# ---------------------------------------------------------------------------
ch("users", "Users and what each one sees",
   "The demo company has 15 users. All use the password <b>Demo2026pass</b>. Each user has one "
   "or more roles, and the roles decide which modules, pages and buttons appear. This chapter "
   "shows the home page of every user, as they see it on the app they mainly use.")
USERS = [
    ("admin", "Amira Hassan", "System Administrator", "erp"),
    ("ceo", "Karim Farouk", "Executive Management", "erp"),
    ("gm", "Nadia Saleh", "General Manager", "erp"),
    ("finance", "Omar Mansour", "Finance Officer", "erp"),
    ("accountant", "Hoda Ibrahim", "Accountant", "erp"),
    ("salesmgr", "Tarek Youssef", "Sales Manager", "crm"),
    ("sales", "Mona Adel", "Sales Representative (vaccines and medicaments, Delta east)", "crm"),
    ("sales2", "Ahmed Kamal", "Sales Representative (vaccines and medicaments, Delta west and Cairo)", "crm"),
    ("feedrep", "Sara Ezzat", "Sales Representative (feed additives)", "crm"),
    ("marketing", "Dina Lotfy", "Marketing Officer", "crm"),
    ("procurement", "Laila Fathy", "Procurement Officer", "erp"),
    ("inventory", "Rania Samir", "Inventory Controller", "erp"),
    ("warehouse", "Sherif Nabil", "Warehouse Officer", "erp"),
    ("qa", "Yasmin Zaki", "QA Officer", "erp"),
    ("regulatory", "Hany Mostafa", "Regulatory Affairs Officer", "erp"),
]
for u, name, role, app in USERS:
    shot(u, "/crm/my/" if app == "crm" and u != "marketing" else "/", f"{name}: {role}",
         f"Log in as <b>{u}@demo.example</b>. What {name.split()[0]} sees first on "
         f"{'CRM System' if app == 'crm' else 'ERP System'}. The left menu lists the modules "
         f"this role may open; the full list of pages per role is in the table at the start "
         f"of the chapter.", app=app, full=True)
shot("sales", "/crm/my/", "Mona Adel on a phone",
     "Sales representatives mostly use the CRM on a phone. The menu becomes a drawer "
     "(top left) and today's visits and tasks come first.", app="crm", phone=True, full=True)

# ---------------------------------------------------------------------------
ch("contacts", "Contacts",
   "Every company and person the business deals with: customers, vendors, their people and "
   "addresses, and the trading licences Regulatory Affairs checks before regulated products "
   "can be sold.")
shot("admin", "/contacts/", "Contact list",
     "All companies and people. Filters at the top apply as soon as you change them; click a "
     "column title to sort; click anywhere on a row to open it.")
shot("admin", "/contacts/3/", "A customer",
     "A customer record: business type, region, salesperson, species served, herd size, "
     "cold-chain capability, its people and addresses, and its licences with their status. "
     "The licence status decides whether regulated products can be sold to it.", full=True)
shot("admin", "/contacts/22/", "A vendor",
     "A foreign supplier. The same screen as a customer; purchase prices and orders link from "
     "the Purchase module.", full=True)
shot("admin", "/contacts/new/", "New contact form",
     "Create a company or a person. Mandatory fields are marked. The Save bar stays at the "
     "bottom of the screen while you scroll.", full=True)
shot("regulatory", "/contacts/licences/", "Licences to verify (Regulatory Affairs)",
     "All customer licences with expiry and verification status. A new or renewed licence is "
     "<b>Pending</b> until Regulatory Affairs verifies it; only then can the customer buy "
     "regulated products.")
shot("admin", "/contacts/types/", "Configuration: business types",
     "Vet clinic, poultry farm, feed mill, distributor... Used for filters, segments and "
     "assignment rules.")
shot("admin", "/contacts/licence-types/", "Configuration: licence types",
     "Which licences exist and which product categories need them.")

# ---------------------------------------------------------------------------
ch("products", "Products",
   "Veterinary medicines, vaccines and feed additives, with what makes them special in "
   "animal health: registrations per country, target species and withdrawal periods, active "
   "ingredients, cold chain, prescription and controlled status, lots and expiry.")
shot("admin", "/products/", "Product list", "All products with category, unit, prices and "
     "storage condition.")
shot("admin", "/products/10/", "A product", "Everything about one product: identity, "
     "storage, shelf-life rules, active ingredients, target species with meat/milk/egg "
     "withdrawal days, and registrations per country.", full=True)
shot("admin", "/products/new/", "New product form", "The product form, in sections.",
     full=True)
shot("regulatory", "/products/registrations/", "Registrations (Regulatory Affairs)",
     "Registration of each product in each country, with authority, status and expiry. "
     "A product cannot be sold into a country where it is not registered.")
shot("admin", "/products/categories/", "Configuration: product categories",
     "Categories decide whether products are regulated, expire, and how stock is valued "
     "(FIFO or average cost).")

# ---------------------------------------------------------------------------
ch("crm", "CRM: leads, pipeline, accounts and field work",
   "Used by the Sales Manager, the sales representatives and Marketing, mostly in CRM System. "
   "The workflow: a <b>lead</b> (an enquiry) is qualified and becomes an <b>opportunity</b>, "
   "which moves through the stages of its team's pipeline until it is <b>won</b> (a quotation "
   "is created in Sales) or <b>lost</b> (with a reason). Visits, calls and tasks are "
   "<b>activities</b>; planned visits are grouped into <b>visit routes</b>.")
shot("sales", "/crm/my/", "My CRM: the representative's day", "Today's route stops and "
     "today's and overdue activities first, each with Call, WhatsApp and Map buttons, "
     "<b>Done</b> and <b>Log</b>. Below: the representative's figures and targets.",
     app="crm", full=True)
shot("sales", "/crm/pipeline/", "Pipeline board", "One column per stage with its total. "
     "Each card shows the account, amount, close date and next activity; it turns red when "
     "something is overdue or there is no next step. Drag a card to move it, or focus it and "
     "use the arrow keys, or use its <b>Move to</b> menu. <b>Mine / Team / All</b> and the "
     "filters choose what is shown.", app="crm", full=True)
shot("sales", "/crm/pipeline/", "Pipeline on a phone", "On a phone a row of stage buttons "
     "jumps to each stage.", app="crm", phone=True)
shot("sales", "/crm/leads/", "Leads list", "Enquiries not yet qualified. Score (hot / warm "
     "/ cold), source, owner and team.", app="crm")
shot("sales", "/crm/leads/new/", "New lead form", "Record an enquiry. If no owner is chosen, "
     "the assignment rules pick a team and a representative (see the Assignments chapter).",
     app="crm", full=True)
shot("sales", "/crm/leads/3/", "Step 1: a lead", "A lead's page. The main button is "
     "<b>Qualify</b> (turns it into an opportunity). The Next step panel shows the next "
     "planned activity or buttons to plan one. Score breakdown, duplicates and history are "
     "below.", app="crm", full=True)
shot("sales", "/crm/leads/9/", "Step 2: an opportunity, early stage", "Stage steps across "
     "the top. The main button follows the stage (Schedule visit, Log visit...). Counters for "
     "quotations, orders and activities; timeline of what happened.", app="crm", full=True)
shot("sales", "/crm/leads/7/", "Step 3: proposal sent", "At this stage the main button is "
     "<b>Create quotation</b>, which creates a draft quotation in Sales with the "
     "opportunity's products.", app="crm", full=True)
shot("salesmgr", "/crm/leads/19/", "Step 4a: won", "A won opportunity, with its quotation "
     "and order linked.", app="crm", full=True)
shot("salesmgr", "/crm/leads/24/", "Step 4b: lost", "A lost opportunity keeps its lost "
     "reason; <b>Restore</b> brings it back.", app="crm", full=True)
shot("sales", "/crm/opportunities/", "Opportunities list", "All opportunities the user may "
     "see, with stage, amount, probability and close date.", app="crm")
shot("sales", "/crm/accounts/", "Accounts", "Customers and prospects with status (prospect, "
     "active, lapsed, lost), tier and last visit.", app="crm")
shot("sales", "/crm/accounts/1/", "An account: everything on one page", "Last order, 12-month "
     "sales and orders (from the ERP), open pipeline, last and next visit. Tabs: overview, "
     "opportunities, activities, sales, near-expiry offers, licences, key people.",
     app="crm", full=True)
shot("sales", "/crm/accounts/1/", "An account on a phone", "", app="crm", phone=True,
     full=True)
shot("sales", "/crm/activities/", "Activities", "Calls, visits, tasks and offers: overdue, "
     "today, planned and done.", app="crm")
shot("sales", "/crm/activities/new/", "Plan an activity", "Type, summary, due date, "
     "assignee and what it is about (account, lead, campaign).", app="crm", full=True)
shot("sales", "/crm/log/?kind=visit&partner=1", "Log a visit in two taps", "Opened from an "
     "account, a lead or a route stop: one text box (what happened) and an optional "
     "follow-up date.", app="crm", phone=True)
shot("sales", "/crm/calendar/", "Calendar", "Activities by day for the month.", app="crm")
shot("sales", "/crm/routes/", "Visit routes", "Planned field days.", app="crm")
shot("sales", "/crm/routes/1/", "A visit route", "Stops in order with Call / WhatsApp / Map, "
     "<b>Check in</b> (records the time and, if allowed, the phone's position) and "
     "<b>Visit report</b>.", app="crm", full=True)
shot("sales", "/crm/routes/1/", "A visit route on a phone", "", app="crm", phone=True,
     full=True)
shot("salesmgr", "/crm/leads/import/", "Import leads", "Upload a CSV, preview the rows and "
     "errors, then import.", app="crm")
shot("marketing", "/crm/campaigns/", "Campaigns", "Vaccination seasons, outbreaks, launches.",
     app="crm")
shot("marketing", "/crm/campaigns/1/", "A campaign", "Targets (accounts) with their status, "
     "the leads and activities it produced.", app="crm", full=True)
shot("marketing", "/crm/segments/2/", "A segment", "Saved criteria (business type, species, "
     "regions, herd size, status, product line, representative) and the accounts that match.",
     app="crm", full=True)
shot("salesmgr", "/crm/reports/", "CRM reports", "Pipeline, win/loss, forecast, "
     "activities per representative, conversion, lapsed customers, targets.", app="crm")
shot("salesmgr", "/crm/reports/pipeline/", "Report example: pipeline analysis", "",
     app="crm", full=True)
shot("salesmgr", "/crm/briefing/", "CRM briefing", "For managers: the main CRM figures with "
     "a one-line finding per chart.", app="crm", full=True)
shot("salesmgr", "/crm/settings/", "CRM settings", "Product lines, stages, targets, "
     "assignment rules, scoring rules, activity types and activity plans.", app="crm")

# ---------------------------------------------------------------------------
ch("sales", "Sales",
   "Quotations, sales orders, approvals and invoicing. The workflow: <b>quotation</b> "
   "(draft) → <b>sent</b> → <b>confirmed</b>. At confirmation the system checks every line "
   "(licence, registration in the customer's country, cold chain, shelf life, credit hold). "
   "If the discount or the customer's credit limit is exceeded, the order waits in <b>To "
   "approve</b>. A confirmed order creates a <b>delivery</b> in Inventory; after delivery "
   "Finance creates the <b>invoice</b>.")
shot("sales", "/sales/quotations/", "Quotations", "The representative's own quotations "
     "(representatives only see their own).")
shot("sales", "/sales/orders/new/", "New quotation", "Customer, dates, lines with product, "
     "quantity, price, discount and tax; totals update as you type.", full=True)
shot("sales", "/sales/orders/6/", "Step 1: draft quotation", "The main button sends or "
     "confirms. PDF prints the quotation.", full=True)
shot("sales", "/sales/orders/7/", "Step 2: quotation sent", "", full=True)
shot("salesmgr", "/sales/orders/5/", "Step 3: waiting for approval", "This order exceeds "
     "the allowed discount and the customer's credit limit, so it needs approval: the "
     "discount by the Sales Manager or General Manager, the credit by Finance or the General "
     "Manager. The approvers see <b>Approve</b> and <b>Reject</b>.", full=True)
shot("salesmgr", "/sales/to-approve/", "To approve list", "Orders waiting for the logged-in "
     "approver.")
shot("salesmgr", "/sales/orders/4/", "Step 4: confirmed sales order", "Status steps show "
     "delivery and invoicing progress; the delivery and invoices are linked below.",
     full=True)
shot("salesmgr", "/sales/orders/1/", "Step 5: done (delivered and invoiced)", "", full=True)
shot("finance", "/sales/to-invoice/", "To invoice (Finance)", "Delivered orders not yet "
     "invoiced.")
shot("salesmgr", "/sales/pricelists/1/", "A price list", "Fixed prices, discounts or formulas "
     "by product, category, quantity and dates.", full=True)
shot("salesmgr", "/sales/terms/1/", "Customer terms", "Per customer: price list, payment "
     "terms, credit limit and credit hold.", full=True)
shot("salesmgr", "/sales/analysis/", "Sales analysis", "Revenue, quantity and margin by "
     "customer, product, region and salesperson.", full=True)

# ---------------------------------------------------------------------------
ch("purchase", "Purchase and planning",
   "From demand to supplier. The workflow: sales history and a <b>demand forecast</b> give a "
   "<b>purchase plan</b> (approved by the General Manager) → <b>request for quotation</b> → "
   "<b>purchase order</b> (orders above the approval value wait for the General Manager or "
   "management) → <b>receipt</b> in Inventory → QA → <b>vendor bill</b>.")
shot("procurement", "/planning/history/", "Sales history", "Monthly sales per product and "
     "region, imported from files and taken from this system's own invoices.")
shot("procurement", "/planning/forecasts/2/", "A demand forecast", "Forecast per product and "
     "region with the method used and its accuracy.", full=True)
shot("procurement", "/planning/forecasts/2/product/73/", "Forecast for one product", "",
     full=True)
shot("procurement", "/planning/plans/1/", "Purchase plan (Procurement)", "Recommended "
     "quantity per product: demand over lead time and coverage, plus safety stock, minus "
     "usable stock and open orders, rounded to the vendor's minimum. Procurement can "
     "override a line with a reason, then submits the plan.", full=True)
shot("gm", "/planning/plans/1/", "Purchase plan (General Manager decides)", "The General "
     "Manager approves or rejects each line or the whole plan.", full=True)
shot("procurement", "/purchase/rfqs/", "Requests for quotation", "")
shot("procurement", "/purchase/orders/new/", "New request for quotation", "Vendor, lines "
     "and import details (permit, origin, incoterm, ports, shipping, arrival).", full=True)
shot("procurement", "/purchase/orders/3/", "Step 1: RFQ sent", "", full=True)
shot("gm", "/purchase/orders/2/", "Step 2: waiting for approval", "Above the approval value "
     "the order waits for the General Manager or management.", full=True)
shot("gm", "/purchase/to-approve/", "To approve (General Manager)", "")
shot("procurement", "/purchase/orders/1/", "Step 3: confirmed purchase order", "The receipt "
     "is created in Inventory; receipt and billing progress show on the order.", full=True)
shot("procurement", "/purchase/orders/4/", "Step 4: done (received and billed)", "",
     full=True)
shot("procurement", "/purchase/to-bill/", "To bill", "Received goods not yet billed.")
shot("procurement", "/purchase/prices/", "Vendor prices", "Price, currency, minimum order "
     "quantity and lead time per vendor and product.")
shot("procurement", "/purchase/analysis/", "Purchase analysis", "", full=True)

# ---------------------------------------------------------------------------
ch("inventory", "Inventory",
   "Stock by lot and location, with expiry. Receipts go to <b>quarantine</b> until QA "
   "releases them. Deliveries pick the earliest-expiring sellable lots (FEFO). Counts, "
   "write-offs (two approvals: General Manager and QA), recalls and valuation.")
shot("warehouse", "/inventory/", "Inventory overview", "What is waiting today: receipts, "
     "deliveries, checks, counts and alerts.", full=True)
shot("warehouse", "/inventory/receipts/", "Receipts", "")
shot("warehouse", "/inventory/transfers/129/", "Step 1: receipt ready", "Enter the lots, "
     "expiry dates and quantities received, then validate. Goods go to quarantine.",
     full=True)
shot("qa", "/inventory/quality/", "Quality checks (QA)", "Lots waiting in quarantine.")
shot("qa", "/inventory/quality/17/", "Step 2: QA check", "QA records approved and rejected "
     "quantities. Approved stock moves to sellable stock.", full=True)
shot("warehouse", "/inventory/transfers/128/", "Step 3: receipt done", "", full=True)
shot("warehouse", "/inventory/deliveries/", "Deliveries", "")
shot("warehouse", "/inventory/transfers/136/", "Delivery ready", "Lots reserved by earliest "
     "expiry; cold-chain products need the packing check ticked before validation. The "
     "delivery note PDF lists lots and expiry dates.", full=True)
shot("warehouse", "/inventory/transfers/134/", "Delivery waiting for stock", "", full=True)
shot("warehouse", "/inventory/transfers/133/", "Delivery done", "", full=True)
shot("warehouse", "/inventory/transfers/135/", "Customer return", "Returned goods go to "
     "quarantine; QA decides to restock or write off.", full=True)
shot("warehouse", "/inventory/transfers/new/internal/", "New internal transfer", "",
     full=True)
shot("inventory", "/inventory/stock/", "Stock on hand", "By product, lot and location, with "
     "value.")
shot("inventory", "/inventory/lots/6/", "A lot (traceability)", "Where the lot came from "
     "(receipt, vendor, order, QA) and where it went (every move and customer delivery).",
     full=True)
shot("inventory", "/inventory/expiry/", "Expiry", "Near-expiry and expired lots, with offers "
     "made to customers and the projected unsold quantity.", full=True)
shot("inventory", "/inventory/counts/1/", "A stock count", "Counts are assigned to a person. "
     "The count sheet is blind (no expected quantity). Differences above the tolerance or "
     "value need approval.", full=True)
shot("inventory", "/inventory/scraps/", "Write-offs", "")
shot("gm", "/inventory/scraps/1/", "Write-off waiting for approval", "Needs both the General "
     "Manager and QA, in either order. The stock is blocked meanwhile.", full=True)
shot("gm", "/inventory/approvals/", "Approvals (General Manager / QA)", "Write-offs and count "
     "adjustments waiting for the logged-in approver.")
shot("qa", "/inventory/recalls/new/", "Start a recall", "Choose the lots and the reason; "
     "the lots are blocked at once and the customers who received them are listed.",
     full=True)
shot("inventory", "/inventory/valuation/", "Valuation", "", full=True)
shot("finance", "/inventory/landed-costs/new/", "Landed costs", "Freight, insurance, duty and "
     "clearance split over receipts.", full=True)
shot("inventory", "/inventory/warehouses/2/", "A warehouse and its locations", "", full=True)

# ---------------------------------------------------------------------------
ch("accounting", "Accounting",
   "Invoices and bills, payments, bank statements, journal entries and financial reports. "
   "Most entries are created automatically from sales, purchases and stock.")
shot("finance", "/accounting/invoices/", "Customer invoices", "")
shot("finance", "/accounting/invoices/112/", "A posted invoice", "Lines list the lots and "
     "expiry dates delivered. <b>Register payment</b> records the customer's payment.",
     full=True)
shot("finance", "/accounting/invoices/113/", "A draft credit note", "", full=True)
shot("finance", "/accounting/invoices/1/", "A vendor bill", "", full=True)
shot("finance", "/accounting/payments/new/", "Register a payment", "", full=True)
shot("accountant", "/accounting/statements/1/", "Bank statement reconciliation", "Each "
     "line is matched with an invoice or payment, or booked to an account (fees, "
     "interest). Suggestions match by amount and reference.", full=True)
shot("accountant", "/accounting/entries/335/", "A journal entry", "", full=True)
shot("accountant", "/accounting/reports/", "Financial reports", "Trial balance, general "
     "ledger, profit and loss, balance sheet, aged receivables and payables, VAT.")
shot("accountant", "/accounting/reports/profit-loss/", "Profit and loss", "", full=True)
shot("accountant", "/accounting/reports/aged/", "Aged receivables", "", full=True)
shot("accountant", "/accounting/accounts/", "Chart of accounts", "")
shot("finance", "/accounting/settings/", "Accounting settings", "Lock dates and defaults.",
     full=True)

# ---------------------------------------------------------------------------
ch("reporting", "Reporting",
   "For management, the General Manager and Finance: the main figures across the business, "
   "each chart titled with its finding.")
shot("ceo", "/reporting/", "Executive briefing", "", full=True)
shot("gm", "/reporting/stock/", "Stock health", "", full=True)
shot("gm", "/reporting/write-offs/", "Write-offs and recovery", "", full=True)

# ---------------------------------------------------------------------------
ch("settings", "Settings (System Administrator)",
   "Users and roles, companies, business rules, reference data, exchange rates and the "
   "audit trail.")
shot("admin", "/settings/users/", "Users", "Every user with roles and status.")
shot("admin", "/settings/users/6/", "A user", "Roles (several allowed), companies, "
     "language, active / locked.", full=True)
shot("admin", "/settings/rules/", "Business rules", "Every threshold the system uses "
     "(near-expiry days, approval values, discount limits, CRM follow-up days...), editable "
     "per company.", full=True)
shot("admin", "/settings/reference/", "Reference data", "Currencies, countries, regions, "
     "units, species, authorities, reason codes.")
shot("admin", "/settings/audit/", "Audit trail", "Every change, approval and movement: who, "
     "when, what, before and after.")

# ---------------------------------------------------------------------------
ch("assign", "Assignments: who gets what, today",
   "This chapter collects every place where the system gives work to a person, so you can "
   "say what to change. The tables after the screenshots describe the exact rules the "
   "system applies today.")
shot("salesmgr", "/crm/settings/assignment/", "Lead assignment rules", "Rules are tried in "
     "order (sequence). The first rule that matches the lead's region, product line, business "
     "type and minimum score gives it a team and a representative.", app="crm")
shot("salesmgr", "/crm/settings/assignment/2/", "An assignment rule", "If <b>User</b> is "
     "empty, the team member who covers the lead's region and has the fewest open leads gets "
     "it.", app="crm", full=True)
shot("salesmgr", "/crm/teams/1/", "A sales team and its members", "Each member has a "
     "territory (regions), may or may not receive automatic assignments, and may have a "
     "maximum number of open leads.", app="crm", full=True)
shot("salesmgr", "/crm/teams/1/members/1/", "A team member", "", app="crm", full=True)
shot("salesmgr", "/crm/leads/?unassigned=1", "Unassigned leads", "Leads no rule could "
     "assign. <b>Assign all</b> runs the rules again.", app="crm")
shot("salesmgr", "/crm/leads/5/", "An unassigned lead", "The <b>Assign</b> action runs the "
     "rules for this lead; the owner can also be chosen by editing it.", app="crm", full=True)
shot("salesmgr", "/crm/accounts/1/edit/", "Account representatives", "Each account has one "
     "representative per product line (in the CRM), and separately one salesperson on the "
     "contact (used by Sales).", app="crm", full=True)
shot("salesmgr", "/crm/settings/plans/1/", "Activity plan", "A plan creates several "
     "activities at once; each step goes to the record's salesperson, the team leader or a "
     "named user.", app="crm", full=True)
shot("sales", "/crm/activities/new/", "Activity assignee", "Activities are assigned to one "
     "user; only that user or a sales manager can change them.", app="crm", full=True)
shot("inventory", "/inventory/counts/new/", "Stock count: assigned counter", "", full=True)

json.dump({"chapters": CH, "shots": S}, open(sys.argv[1], "w"), indent=1)
print(len(CH), "chapters", len(S), "shots")
