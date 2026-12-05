"""The shell and the page building blocks: module menu, breadcrumbs,
recently viewed records, the command palette, sortable lists and the status
helpers."""
from django.template import Context, Template
from django.test import RequestFactory, override_settings

from contacts.models import Partner

from . import registry
from .context_processors import build_nav
from .models import RecentItem
from .status import tone
from .templatetags.core_tags import status_steps
from .testing import FoundationTestCase, make_company, make_user


class NavTests(FoundationTestCase):
    def nav(self, role, path="/"):
        request = RequestFactory().get(path)
        request.user = self.users[role]
        request.company = self.company
        return {s["key"]: s for s in build_nav(request)}

    def test_items_are_grouped_daily_reports_configuration(self):
        inv = self.nav("admin")["inventory"]
        self.assertEqual([g["key"] for g in inv["groups"]], ["", "reports", "config"])
        daily = [i["label"] for i in inv["groups"][0]["items"]]
        self.assertIn("Receipts", daily)
        self.assertNotIn("Warehouses", daily)
        self.assertIn("Warehouses", [i["label"] for i in inv["groups"][2]["items"]])
        # the module opens on its first daily page
        self.assertEqual(inv["url"], inv["groups"][0]["items"][0]["url"])

    def test_every_nav_group_is_known(self):
        known = {g for g, _ in registry.NAV_GROUPS}
        for s in registry.NAV.values():
            for i in s.items:
                self.assertIn(i.group, known, f"{s.key}: {i.label}")

    def test_no_page_is_listed_twice(self):
        seen = {}
        for s in registry.NAV.values():
            for i in s.items:
                self.assertNotIn(i.url_name, seen, f"{i.url_name} in {s.key} and "
                                                   f"{seen.get(i.url_name)}")
                seen[i.url_name] = s.key

    def test_only_the_longest_match_is_active(self):
        nav = self.nav("admin", "/inventory/receipts/12/")
        inv = nav["inventory"]
        active = [i["label"] for i in inv["items"] if i["active"]]
        self.assertEqual(active, ["Receipts"])   # not "Overview" at /inventory/ as well
        self.assertTrue(inv["active"])
        self.assertEqual(sum(s["active"] for s in nav.values()), 1)

    def test_exact_item_is_not_active_below_its_url(self):
        registry.register_nav("zz-test", "Test", "bi-x", order=999, items=[
            registry.NavItem("Start", "core:search", exact=True)])
        try:
            nav = self.nav("admin", "/search/results/12/")
            self.assertFalse(any(i["active"] for i in nav["zz-test"]["items"]))
            nav = self.nav("admin", "/search/")
            self.assertTrue(nav["zz-test"]["items"][0]["active"])
        finally:
            registry.NAV.pop("zz-test")

    def test_configuration_opens_when_one_of_its_pages_is_open(self):
        inv = self.nav("admin", "/inventory/warehouses/")["inventory"]
        self.assertTrue(inv["groups"][-1]["open"])
        inv = self.nav("admin", "/inventory/receipts/")["inventory"]
        self.assertFalse(inv["groups"][-1]["open"])

    def test_roles_still_filter_modules(self):
        nav = self.nav("warehouse")
        self.assertIn("inventory", nav)
        self.assertNotIn("accounting", nav)

    @override_settings(NAV_SECTIONS=["home", "inventory"])
    def test_nav_sections_setting_keeps_only_those_modules(self):
        self.assertEqual(set(self.nav("admin")), {"home", "inventory"})
        r = self.client_for("admin").get("/")
        self.assertEqual([m["key"] for m in r.context["modules"]], ["inventory"])

    @override_settings(NAV_HIDE=["crm", "accounting"])
    def test_nav_hide_setting_drops_modules(self):
        nav = self.nav("admin")
        self.assertNotIn("accounting", nav)
        self.assertNotIn("crm", nav)
        self.assertIn("sales", nav)

    def test_sidebar_shows_the_open_module_pages(self):
        r = self.client_for("admin").get("/inventory/receipts/")
        self.assertContains(r, 'data-view="pages"')
        self.assertContains(r, "All modules")
        self.assertContains(r, 'aria-current="page"')
        r = self.client_for("admin").get("/")
        self.assertContains(r, 'data-view="modules"')

    def test_home_lists_modules_with_task_counts(self):
        r = self.client_for("admin").get("/")
        keys = [m["key"] for m in r.context["modules"]]
        self.assertIn("inventory", keys)
        self.assertNotIn("home", keys)
        self.assertContains(r, "Your modules")
        r = self.client_for("warehouse").get("/")
        self.assertNotIn("accounting", [m["key"] for m in r.context["modules"]])


class BreadcrumbTests(FoundationTestCase):
    def test_list_page_shows_its_module(self):
        r = self.client_for("admin").get("/inventory/receipts/")
        self.assertEqual(r.context["breadcrumbs"], [("Inventory", "/inventory/")])

    def test_record_page_shows_module_and_list(self):
        p = Partner.objects.create(company=self.company, name="Fictional Farm")
        r = self.client_for("admin").get(f"/contacts/{p.pk}/")
        self.assertEqual(r.context["breadcrumbs"],
                         [("Contacts", "/contacts/")])  # the list is the module's start
        r = self.client_for("admin").get("/contacts/tags/new/")
        self.assertEqual(r.context["breadcrumbs"], [("Contacts", "/contacts/"),
                                                    ("Tags", "/contacts/tags/")])
        self.assertContains(r, 'aria-label="Breadcrumb"')

    def test_view_can_override_breadcrumbs(self):
        from django.shortcuts import render
        request = RequestFactory().get("/inventory/receipts/")
        request.user, request.company = self.users["admin"], self.company
        html = render(request, "core/base.html",
                      {"breadcrumbs": [("Custom", "/x/")]}).content.decode()
        self.assertIn('href="/x/">Custom</a>', html)
        self.assertNotIn('href="/inventory/">Inventory</a></li>', html)

    def test_home_has_no_breadcrumbs(self):
        self.assertEqual(self.client_for("admin").get("/").context["breadcrumbs"], [])


class RecentItemTests(FoundationTestCase):
    def setUp(self):
        self.partners = [Partner.objects.create(company=self.company, name=f"Fictional Farm {n}")
                         for n in range(12)]

    def test_opening_a_record_remembers_it(self):
        c = self.client_for("sales")
        c.get(f"/contacts/{self.partners[0].pk}/")
        item = RecentItem.objects.get(user=self.users["sales"])
        self.assertEqual(item.url, f"/contacts/{self.partners[0].pk}/")
        self.assertIn("Fictional Farm 0", item.label)
        self.assertEqual(item.module, "Contacts")
        self.assertEqual(item.company, self.company)

    def test_lists_forms_and_exports_are_not_remembered(self):
        c = self.client_for("admin")
        c.get("/contacts/")
        c.get("/contacts/new/")
        c.get(f"/contacts/{self.partners[0].pk}/edit/")
        c.get(f"/contacts/{self.partners[0].pk}/?export=pdf")
        self.assertFalse(RecentItem.objects.exists())

    def test_keeps_the_last_ten_newest_first(self):
        c = self.client_for("admin")
        for p in self.partners:
            c.get(f"/contacts/{p.pk}/")
        c.get(f"/contacts/{self.partners[3].pk}/")   # seen again: moves to the top
        items = list(RecentItem.objects.filter(user=self.users["admin"]))
        self.assertEqual(len(items), 10)
        self.assertEqual(items[0].url, f"/contacts/{self.partners[3].pk}/")
        self.assertEqual(len({i.url for i in items}), 10)

    def test_each_user_sees_only_their_own(self):
        self.client_for("admin").get(f"/contacts/{self.partners[0].pk}/")
        r = self.client_for("sales").get("/")
        self.assertEqual(r.context["recent"], [])
        r = self.client_for("admin").get("/")
        self.assertEqual(len(r.context["recent"]), 1)


class PaletteTests(FoundationTestCase):
    def test_login_required(self):
        from django.test import Client
        r = Client().get("/palette/?q=rec")
        self.assertEqual(r.status_code, 302)

    def test_pages_follow_roles(self):
        r = self.client_for("warehouse").get("/palette/?q=receipts").json()
        self.assertIn("/inventory/receipts/", [p["url"] for p in r["pages"]])
        r = self.client_for("warehouse").get("/palette/?q=invoices").json()
        self.assertFalse([p for p in r["pages"] if p["url"].startswith("/accounting/")])
        r = self.client_for("finance").get("/palette/?q=invoices").json()
        self.assertTrue([p for p in r["pages"] if p["url"].startswith("/accounting/")])

    def test_words_match_module_and_page(self):
        r = self.client_for("admin").get("/palette/?q=inventory lots").json()
        self.assertEqual([p["url"] for p in r["pages"]], ["/inventory/lots/"])

    def test_records_are_company_scoped_and_role_checked(self):
        Partner.objects.create(company=self.company, name="Fictional Delta Farm")
        other = make_company("Other Fictional Co")
        Partner.objects.create(company=other, name="Fictional Delta Feeds")
        r = self.client_for("sales").get("/palette/?q=fictional delta").json()
        labels = [x["label"] for x in r["records"]]
        self.assertIn("Fictional Delta Farm", labels)
        self.assertNotIn("Fictional Delta Feeds", labels)
        outsider = make_user(other, "sales", email="sales@other.test")
        from django.test import Client
        c = Client()
        c.force_login(outsider)
        labels = [x["label"] for x in c.get("/palette/?q=fictional delta").json()["records"]]
        self.assertEqual(labels, ["Fictional Delta Feeds"])
        # a role without access to contacts finds no contacts
        self.users["qa"].roles.clear()
        c = self.client_for("qa")
        self.assertEqual(c.get("/palette/?q=fictional delta").json()["records"], [])

    def test_empty_query_lists_recent_records(self):
        p = Partner.objects.create(company=self.company, name="Fictional Farm")
        c = self.client_for("admin")
        c.get(f"/contacts/{p.pk}/")
        r = c.get("/palette/").json()
        self.assertEqual([x["url"] for x in r["recent"]], [f"/contacts/{p.pk}/"])
        self.assertEqual(r["pages"], [])

    def test_palette_is_in_every_page(self):
        r = self.client_for("admin").get("/inventory/receipts/")
        self.assertContains(r, 'id="palette"')
        self.assertContains(r, "core/app.js")


class ListTests(FoundationTestCase):
    def setUp(self):
        for name in ("Fictional B", "Fictional A", "Fictional C"):
            Partner.objects.create(company=self.company, name=name, is_customer=True)

    def test_sort_by_column_and_ignore_unknown_fields(self):
        c = self.client_for("admin")
        r = c.get("/contacts/tags/")
        self.assertEqual(r.status_code, 200)
        r = c.get("/contacts/tags/?sort=-name")
        self.assertEqual(r.context["sort"], "-name")
        r = c.get("/contacts/tags/?sort=password")
        self.assertEqual(r.context["sort"], "")

    def test_table_view_sorts_counts_and_links_rows(self):
        from .tables import Col, Filter, table_view
        request = RequestFactory().get("/contacts/", {"sort": "name", "kind": "x"})
        request.user, request.company = self.users["admin"], self.company
        qs = Partner.objects.for_company(self.company)
        r = table_view(request, "Partners", qs, [
            Col("Name", "name", link=lambda o: f"/contacts/{o.pk}/"),
            Col("Computed", lambda o: o.name.upper()),
        ], filters=[Filter("kind", "Kind", choices=[("x", "Ex")], apply=lambda q, v: q)])
        html = r.content.decode()
        self.assertIn("3 results", html)
        self.assertLess(html.index("Fictional A"), html.index("Fictional B"))
        self.assertIn('data-href="/contacts/', html)
        self.assertIn('aria-sort="ascending"', html)
        self.assertIn("Kind: <b>Ex</b>", html)      # active filter chip
        self.assertNotIn(">Filter<", html)            # filters apply at once


class StatusTests(FoundationTestCase):
    def test_one_colour_scale(self):
        self.assertEqual(tone("draft"), "draft")
        self.assertEqual(tone("to_approve"), "waiting")
        self.assertEqual(tone("sale"), "progress")
        self.assertEqual(tone("done"), "done")
        self.assertEqual(tone("cancel"), "stopped")
        self.assertEqual(tone("something-new"), "draft")

    def test_status_badge_tag(self):
        html = Template('{% load core_tags %}{% status_badge "cancel" "Cancelled" %}').render(
            Context())
        self.assertIn('class="status status-stopped"', html)
        self.assertIn(">Cancelled<", html)

    def test_status_steps(self):
        choices = [("draft", "Quotation"), ("sale", "Sales order"), ("done", "Locked"),
                   ("cancel", "Cancelled")]
        steps = status_steps(choices, "sale", skip="cancel")
        self.assertEqual([s["state"] for s in steps], ["done", "current", "next"])
        steps = status_steps(choices, "done", skip="cancel")
        self.assertEqual([s["state"] for s in steps], ["done", "done", "done"])
        html = Template('{% include "core/_status_steps.html" %}').render(
            Context({"steps": status_steps(choices, "sale", skip="cancel")}))
        self.assertIn('aria-current="step"', html)

    def test_history_lists_the_records_audit_trail(self):
        from .services import audit
        audit(self.users["admin"], "update", "Changed the fictional record", "REC-1",
              company=self.company)
        audit(self.users["admin"], "update", "Another record", "REC-2", company=self.company)
        request = RequestFactory().get("/")
        request.company = self.company
        html = Template('{% include "core/_history.html" with ref="REC-1" %}').render(
            Context({"request": request}))
        self.assertIn("Changed the fictional record", html)
        self.assertNotIn("Another record", html)


class FormTests(FoundationTestCase):
    def test_error_summary_and_sticky_actions(self):
        r = self.client_for("admin").post("/contacts/tags/new/", {"name": "", "color": "x"})
        self.assertContains(r, 'class="error-summary"')
        self.assertContains(r, 'class="form-actions"')
        self.assertContains(r, 'href="#field-name"')

    def test_sections_group_fields(self):
        from django import forms

        class F(forms.Form):
            a = forms.CharField()
            b = forms.CharField()
            c = forms.CharField()
            sections = [("First", ["a"]), ("Second", ["b"])]

        html = Template('{% include "core/_fields.html" %}').render(Context({"form": F()}))
        self.assertIn("<legend>First</legend>", html)
        self.assertIn("<legend>Second</legend>", html)
        self.assertIn("Other details", html)   # c follows in a last section
