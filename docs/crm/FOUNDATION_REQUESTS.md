# Foundation requests from the CRM branch

The CRM branch may not edit `config/` (beyond its own lines), `core/`,
`contacts/` or `products/`. These are the changes it would like. Each one says
how the CRM works around it today.

## 1. Reminders for a specific user (done at the merge)

**Done:** `ReminderSpec(users=[user_id, ...])` and `Reminder.users`. Offer
follow-ups now go to the rep who made the offer plus `sales_manager`.

`core.Reminder.visible_to` is role-based, so a reminder such as "Mona has 4
overdue activities" is visible to every holder of the `sales` role.

- **Request:** an optional `users` list on `ReminderSpec` / `Reminder`
  (user ids); when set, only those users (and superusers) see it.
- **Workaround:** per-rep overdue reminders are addressed to `sales_manager`
  only; each rep gets a dashboard task line (`register_tasks` is per request)
  and a daily in-app notification of their own overdue activities.

## 2. Shared executive briefing

Theis had one executive briefing (UC-54). The foundation has none.

- **Request:** `registry.register_briefing(fn, order)` where
  `fn(request, filters) -> [BriefingSection]` (KPIs, charts, each with a
  headline and the four-step analysis), and a `core` page that renders all
  sections for `management` and `gm`.
- **Workaround:** the CRM has its own briefing page (`/crm/briefing/`) built
  with `crm/briefing.py`, which already returns sections in that shape so it
  can be moved under the shared page without rewriting.

## 3. Product line on users

Theis linked sales reps to product categories. The foundation `User` has
`regions` but no product lines.

- **Request:** none needed if the CRM's `crm.ProductLine` and
  `crm.TeamMember` are accepted as the place for it. If the ERP sales app needs
  "which product lines does this rep sell", it should read
  `crm.services.product_lines_for(user)`.

## 4. A per-product-line salesperson on the partner

`contacts.Partner.salesperson` holds one rep. Customers often have one rep
for vaccines and medicaments and another for feed additives.

- **Workaround:** `crm.AccountRep` (account, product line, rep). The partner's
  own `salesperson` is kept as the main rep and is filled when empty.

## 5. Lost reasons

Lost reasons reuse `core.ReasonCode` with kind `lost-reason` (already seeded).
No change needed; noted so the kind is not renamed.

## 6. Exact-match navigation items

The shell marks a menu item active when the page path starts with the item's
URL. A module's start page at the module root (`/crm/`) is therefore marked
active on every page of the module, next to the page actually open.

- **Request:** an `exact=True` option on `NavItem`, or matching on the
  longest URL only.
- **Workaround:** "My CRM" is served at `/crm/my/`; `/crm/` redirects there.

## 7. Dialling code on countries

WhatsApp links need numbers in international form. Numbers are often stored
in national form ("0100 …").

- **Request:** a `dial_code` field on `core.Country` (e.g. "20" for Egypt).
- **Workaround:** `crm/contact.py` keeps a small table of dialling codes.
