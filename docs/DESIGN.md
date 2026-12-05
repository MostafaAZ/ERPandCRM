# Design system

How screens in the ERP and the CRM are built, so every module looks and
behaves the same. The shell and every block below live in `core/`. Copy the
examples; don't restyle a block inside one app.

Principles:

- **One primary action per page.** Other actions go in a "More" menu.
- **The next step is obvious.** Record pages show where the record is in its
  life (status steps) and offer the action that moves it on.
- **Daily work first.** Reports and configuration sit below it in the menu.
- **Light, quiet, readable.** WCAG AA contrast, a visible focus ring, no
  colour without a meaning.
- **Plain HTML first.** Everything works without JavaScript. `core/app.js`
  only makes it quicker. There is no framework, no CDN and no build step;
  Bootstrap 5 is bundled.

## 1. Shell

### Menu

Each app registers one module in its `hooks.py`. `group` places a page:

| `group`     | Shown as                                             |
|-------------|------------------------------------------------------|
| `""`        | daily work (top, no heading)                         |
| `"reports"` | under "Reports"                                      |
| `"config"`  | under "Configuration", collapsed until one is open   |

```python
registry.register_nav("sales", "Sales", "bi-cart3", order=30, items=[
    NavItem("Quotations", "sales:quotations", roles=R.VIEW, order=10),
    NavItem("Sales orders", "sales:orders", roles=R.VIEW, order=11),
    NavItem("Sales analysis", "sales:analysis", roles=R.ANALYSIS, order=30, group="reports"),
    NavItem("Price lists", "sales:pricelists", roles=R.VIEW, order=20, group="config"),
])
```

- The module opens on its first daily page.
- Only the page with the longest matching URL is highlighted. Set
  `exact=True` for a page that should light up on its own URL only.
- List each page once, in the module that owns it.
- `NAV_SECTIONS` / `NAV_HIDE` (environment) still choose which modules a
  deployment shows.

### Breadcrumbs

They are automatic: *Module › Page*, followed by the page heading. A view can
replace them:

```python
return render(request, "sales/order.html", {
    "order": so,
    "breadcrumbs": [("Sales", "/sales/quotations/"), ("Quotations", "/sales/quotations/")],
})
```

### Command palette and recent records

- Open it with Ctrl+K, ⌘K or `/`, or by clicking the search box.
- It finds:
  - menu pages the user may open;
  - records, through every app's `register_search` hook;
  - the last 10 records the user opened.
- A record page is remembered automatically when its path ends in a number
  (`/sales/orders/12/`). Its label is the page `<title>`, so give record pages
  a meaningful `{% block title %}`.
- To remember another page, call it from the view:

  ```python
  from core.recent import remember
  remember(request, f"{plan.name} – {plan.category}", plan.get_absolute_url(), "Purchase")
  ```

### Phones

- The sidebar becomes a drawer.
- Tables scroll sideways with the first column fixed.
- The primary action (`.page-primary`) floats at the bottom right.

## 2. Page header

`core/base.html` renders the breadcrumbs, then the blocks `page_title`,
`page_status` and `page_actions`. Empty blocks take no space. `title` and
`content` work as before, so older templates keep their own heading.

```django
{% extends "core/base.html" %}{% load i18n core_tags %}
{% block title %}{{ order.name }}{% endblock %}
{% block page_title %}{{ order.name }}{% endblock %}
{% block page_status %}{% status_badge order.state order.get_state_display %}{% endblock %}
{% block page_actions %}
  <div class="dropdown">
    <button class="btn btn-sm btn-outline-secondary dropdown-toggle" data-bs-toggle="dropdown">{% translate "More" %}</button>
    <ul class="dropdown-menu dropdown-menu-end">
      <li><a class="dropdown-item" href="?export=pdf">{% translate "Print PDF" %}</a></li>
      <li><button class="dropdown-item text-danger" form="cancel-form">{% translate "Cancel order" %}</button></li>
    </ul>
  </div>
  <button class="btn btn-sm btn-primary page-primary" form="confirm-form">{% translate "Confirm" %}</button>
{% endblock %}
{% block content %}…{% endblock %}
```

Put the primary action last, with the class `page-primary`.

## 3. Status

### Badge

There is one colour scale for every status (`core/status.py`):

| Tone       | Colour | Meaning                                    | Examples                         |
|------------|--------|--------------------------------------------|----------------------------------|
| `draft`    | grey   | not started                                | draft, quotation, RFQ            |
| `waiting`  | amber  | someone has to act                         | to approve, waiting, quarantine  |
| `progress` | blue   | under way                                  | confirmed, ready, sent, in payment |
| `done`     | green  | finished well                              | done, posted, paid, released     |
| `stopped`  | red    | cancelled, rejected, blocked or expired    | cancel, rejected, expired        |

```django
{% status_badge order.state order.get_state_display %}
```

- In a list, `Col("Status", "state", fmt="badge")` uses the same badge.
- Map new codes once with `core.status.register_tones({"won": "done"})`.

### Steps

```django
{% status_steps order.STATES order.state skip="cancel" as steps %}
{% include "core/_status_steps.html" %}
```

Steps before the current one are marked done; the current one is
highlighted. Show the cancelled state as the badge, not as a step.

## 4. Record page

From top to bottom:

1. page header;
2. status steps;
3. key facts;
4. counters for related records, each opening the related list filtered to
   this record;
5. tabs for the lines, the related records and the history.

```django
<div class="card mb-3"><div class="card-body">
  <dl class="record-facts">
    <div><dt>{% translate "Customer" %}</dt><dd><a href="{{ order.customer.get_absolute_url }}">{{ order.customer }}</a></dd></div>
    <div><dt>{% translate "Order date" %}</dt><dd class="text-nowrap">{{ order.date_order|date:"d M Y" }}</dd></div>
    <div><dt>{% translate "Total" %}</dt><dd class="text-nowrap">{{ order.amount_total|money:order.currency }}</dd></div>
  </dl>
</div></div>

<div class="rel-counts">
  <a class="rel-count" href="/inventory/deliveries/?origin={{ order.name|urlencode }}"><i class="bi bi-truck"></i><b>{{ deliveries|length }}</b>{% translate "Deliveries" %}</a>
  <a class="rel-count {% if not invoices %}is-zero{% endif %}" href="/accounting/invoices/?origin={{ order.name|urlencode }}"><i class="bi bi-receipt"></i><b>{{ invoices|length }}</b>{% translate "Invoices" %}</a>
</div>

<ul class="nav record-tabs" role="tablist">
  <li class="nav-item"><button class="nav-link active" data-bs-toggle="tab" data-bs-target="#tab-lines" role="tab">{% translate "Lines" %}</button></li>
  <li class="nav-item"><button class="nav-link" data-bs-toggle="tab" data-bs-target="#tab-deliveries" role="tab">{% translate "Deliveries" %}<span class="count-pill">{{ deliveries|length }}</span></button></li>
  <li class="nav-item"><button class="nav-link" data-bs-toggle="tab" data-bs-target="#tab-history" role="tab">{% translate "History" %}</button></li>
</ul>
<div class="tab-content">
  <div class="tab-pane fade show active tab-pane-box" id="tab-lines" role="tabpanel">…</div>
  <div class="tab-pane fade tab-pane-box" id="tab-deliveries" role="tabpanel">…</div>
  <div class="tab-pane fade tab-pane-box" id="tab-history" role="tabpanel">{% include "core/_history.html" with ref=order.name %}</div>
</div>
```

The History tab lists the audit entries whose `record_ref` is the given
reference, for the current company only. Use the same reference you pass to
`core.services.audit`.

## 5. Lists

`core.tables.table_view` (and `Crud`) give every list:

- a search box and filters that apply at once;
- active filters as removable chips, and the result count;
- sortable columns and a sticky header;
- rows that open the record, and no wrapping in dates, numbers or statuses;
- the export buttons.

```python
return table_view(request, "Receipts", qs, [
    Col("Reference", "name", link=lambda p: p.get_absolute_url(), nowrap=True),
    Col("Partner", "partner"),
    Col("Scheduled", "scheduled_date", fmt="date"),
    Col("Status", "state", fmt="badge"),
    Col("Quantity", "total_qty", fmt="qty", sort=False),   # a property: not sortable
], filters=[Filter("state", "Status", choices=Picking.STATES)],
   search=["name", "partner__name"], new_url="/inventory/receipts/new/",
   new_label="New receipt",
   extra={"empty_text": "No receipts yet.", "empty_icon": "bi-truck"})
```

- **Sorting.** A column whose value is a field path (`"partner.name"`) is
  sortable automatically. Use `sort="other__field"` to sort on another field,
  and `sort=False` to turn sorting off.
- **No wrapping.** Dates, numbers, money and statuses never wrap; add
  `nowrap=True` for codes.
- **Columns.** Show one currency column at most, and only when the list mixes
  currencies.
- **Your own list template.** Include `core/_list_toolbar.html` and use the
  classes `table-scroll` › `table data-table`, with `tr.is-link[data-href]`.

## 6. Forms

`core/form.html` gives every form:

- an error summary at the top, linking to each field;
- labels above the fields, with required marks and help text;
- a sticky Save / Cancel bar.

Group the fields into sections on the form class:

```python
class PartnerForm(forms.ModelForm):
    sections = [
        ("Identity", ["name", "name_ar", "ref", "tax_id"]),
        ("Contact", ["email", "phone", "mobile"], "Used on quotations and invoices."),
    ]
```

Fields not listed follow under "Other details". A view can pass
`field_sections` instead.

Line tables come with add and remove buttons. Name the quantity and price
fields to get live line totals and a grand total:

```python
return render(request, "core/form.html", {
    "title": "New quotation", "form": form, "back": "/sales/quotations/",
    "formsets": [{"title": "Lines", "formset": lines, "qty": "product_uom_qty",
                  "price": "price_unit"}],
})
```

The formset needs `can_delete=True`, so that removing a line works on saved
lines too.

## 7. Empty state

```django
{% include "core/_empty.html" with icon="bi-truck" text="No receipts yet." action_url="/inventory/receipts/new/" action_label="New receipt" %}
```

It shows an icon, one sentence and at most one action. When filters hide
every row, say so ("Nothing matches these filters.") instead of offering
"New".

## 8. Look

- Use the design tokens in `core/static/core/app.css` (`--ink`, `--ink-2`,
  `--ink-3`, `--line`, `--brand`, `--st-*`, `--sp-*`, `--fs-*`), never raw
  colours.
- Text colours pass WCAG AA on white. `--ink-3` is the lightest allowed for
  text.
- Focus is a two-ring outline (`--focus`); never remove it.
- Icons are Bootstrap Icons (bundled).
- Right-to-left works through logical properties (`margin-inline-start`,
  `inset-inline-end`). Mixed English and Arabic cells keep their own order.
- Translate visible text: `{% translate %}` in templates, `gettext_noop` (`N_`)
  for labels passed as variables.
