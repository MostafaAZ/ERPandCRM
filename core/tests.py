from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core import registry, reminders
from core.models import (AuditLog, Company, Currency, ExchangeRate, LoginCode, Reminder,
                         Sequence, Uom, UomCategory)
from core.registry import ReminderSpec
from core.rules import rule, set_rule
from core.services import audit, convert
from core.testing import PASSWORD, FoundationTestCase, make_company, make_user


class RulesTests(FoundationTestCase):
    def test_default_then_company_override(self):
        self.assertEqual(rule("max_failed_logins", self.company), Decimal(5))
        set_rule(self.company, "max_failed_logins", 7)
        self.assertEqual(rule("max_failed_logins", self.company), Decimal(7))
        other = make_company("Other Co")
        self.assertEqual(rule("max_failed_logins", other), Decimal(5))

    def test_out_of_range_rejected(self):
        with self.assertRaises(ValidationError):
            set_rule(self.company, "max_failed_logins", 50)

    def test_unknown_rule(self):
        with self.assertRaises(KeyError):
            rule("does_not_exist")


class SequenceTests(FoundationTestCase):
    def test_numbers_increase_per_company(self):
        year = timezone.localdate().year
        self.assertEqual(Sequence.next(self.company, "so"), f"SO/{year}/00001")
        self.assertEqual(Sequence.next(self.company, "so"), f"SO/{year}/00002")
        other = make_company("Other Co")
        self.assertEqual(Sequence.next(other, "so"), f"SO/{year}/00001")

    def test_resets_each_year(self):
        Sequence.next(self.company, "inv", prefix="INV-")
        Sequence.objects.filter(code="inv").update(last_year=2000, next_number=99)
        self.assertEqual(Sequence.next(self.company, "inv"), "INV-00001")


class CurrencyAndUomTests(FoundationTestCase):
    def test_convert_through_company_currency(self):
        usd = Currency.objects.create(code="USD", name="Dollar")
        eur = Currency.objects.create(code="EUR", name="Euro")
        today = timezone.localdate()
        ExchangeRate.objects.create(company=self.company, currency=usd, date=today,
                                    rate=Decimal("50"))
        ExchangeRate.objects.create(company=self.company, currency=eur, date=today,
                                    rate=Decimal("55"))
        egp = self.company.currency
        self.assertEqual(convert(10, usd, egp, self.company), Decimal("500.00"))
        self.assertEqual(convert(110, eur, usd, self.company), Decimal("121.00"))
        self.assertEqual(convert(500, egp, usd, self.company), Decimal("10.00"))

    def test_uses_latest_rate_on_or_before_date(self):
        usd = Currency.objects.create(code="USD", name="Dollar")
        today = timezone.localdate()
        ExchangeRate.objects.create(company=self.company, currency=usd,
                                    date=today - timedelta(days=10), rate=Decimal("40"))
        ExchangeRate.objects.create(company=self.company, currency=usd, date=today,
                                    rate=Decimal("50"))
        egp = self.company.currency
        self.assertEqual(convert(1, usd, egp, self.company, today - timedelta(days=1)),
                         Decimal("40.00"))

    def test_missing_rate(self):
        usd = Currency.objects.create(code="USD", name="Dollar")
        with self.assertRaises(LookupError):
            convert(1, usd, self.company.currency, self.company)

    def test_uom_conversion(self):
        vol = UomCategory.objects.create(name="Volume")
        litre = Uom.objects.create(category=vol, name="L")
        ml = Uom.objects.create(category=vol, name="ml", uom_type=Uom.SMALLER, ratio=1000)
        box = Uom.objects.create(category=self.unit.category, name="Box", uom_type=Uom.BIGGER,
                                 ratio=10)
        self.assertEqual(litre.convert(2, ml), Decimal(2000))
        self.assertEqual(ml.convert(500, litre), Decimal("0.5"))
        self.assertEqual(box.convert(3, self.unit), Decimal(30))
        with self.assertRaises(ValidationError):
            litre.convert(1, self.unit)


class AuditTests(FoundationTestCase):
    def test_audit_is_append_only(self):
        entry = audit(self.users["admin"], "update", "Changed something", "X-1")
        entry.description = "tampered"
        with self.assertRaises(PermissionDenied):
            entry.save()
        with self.assertRaises(PermissionDenied):
            entry.delete()


class RoleTests(FoundationTestCase):
    def test_roles_synced_and_checked(self):
        self.assertTrue(self.users["sales"].has_role("sales"))
        self.assertFalse(self.users["sales"].has_role("finance", "admin"))

    def test_settings_need_admin(self):
        self.assertEqual(self.client_for("sales").get("/settings/users/").status_code, 403)
        self.assertEqual(self.client_for("admin").get("/settings/users/").status_code, 200)

    def test_anonymous_redirected_to_login(self):
        r = Client().get("/contacts/")
        self.assertRedirects(r, "/login/?next=/contacts/", fetch_redirect_response=False)

    def test_every_menu_page_renders_for_every_role(self):
        self.assert_nav_pages_render()


class CompanyScopeTests(FoundationTestCase):
    def test_switch_only_to_allowed_company(self):
        other = make_company("Other Co")
        c = self.client_for("sales")
        self.assertEqual(c.post("/company/", {"company": other.pk}).status_code, 404)
        self.users["sales"].companies.add(other)
        c.post("/company/", {"company": other.pk})
        self.assertContains(c.get("/"), "Other Co")

    def test_user_without_company_is_blocked(self):
        from core.models import User
        u = User.objects.create_user("nobody@x.test", PASSWORD)
        c = Client()
        c.force_login(u)
        self.assertEqual(c.get("/contacts/").status_code, 403)


@override_settings(REQUIRE_2FA=True)
class LoginTests(FoundationTestCase):
    def test_password_then_code(self):
        c = Client()
        r = c.post("/login/", {"email": self.users["sales"].email, "password": PASSWORD})
        self.assertRedirects(r, "/login/verify/", fetch_redirect_response=False)
        code = LoginCode.objects.filter(user=self.users["sales"]).latest("created_at").code
        self.assertEqual(len(mail.outbox), 1)
        r = c.post("/login/verify/", {"code": "000000" if code != "000000" else "111111"})
        self.assertEqual(r.status_code, 200)
        r = c.post("/login/verify/", {"code": code})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        self.assertTrue(AuditLog.objects.filter(action="login").exists())

    def test_lock_after_failed_attempts(self):
        user = self.users["sales"]
        for _ in range(5):
            Client().post("/login/", {"email": user.email, "password": "wrong-password1"})
        user.refresh_from_db()
        self.assertTrue(user.is_locked)
        r = Client().post("/login/", {"email": user.email, "password": PASSWORD})
        self.assertContains(r, "locked")


class ReminderTests(FoundationTestCase):
    def setUp(self):
        self.active = True

        def gen(company):
            if not self.active:
                return []
            return [ReminderSpec(key="test-1", kind="test", roles=["sales"], title="Do X",
                                 explain="e", impact="i", recommendation="r", basis="b")]
        registry.REMINDERS.append(gen)
        self.gen = gen

    def tearDown(self):
        registry.REMINDERS.remove(self.gen)

    def test_open_snooze_resolve(self):
        self.assertEqual(reminders.generate(self.company), 1)
        r = Reminder.objects.get(key="test-1")
        self.assertEqual(reminders.for_user(self.users["sales"], self.company), [r])
        self.assertEqual(reminders.for_user(self.users["finance"], self.company), [])
        self.client_for("sales").post(f"/reminders/{r.pk}/", {"action": "snooze"})
        r.refresh_from_db()
        self.assertEqual(r.status, Reminder.SNOOZED)
        self.active = False
        reminders.generate(self.company)
        r.refresh_from_db()
        self.assertEqual(r.status, Reminder.RESOLVED)
        self.active = True
        reminders.generate(self.company)
        r.refresh_from_db()
        self.assertEqual(r.status, Reminder.OPEN)


class UserReminderTests(FoundationTestCase):
    def test_reminder_for_one_user(self):
        rep = self.users["sales"]
        other = make_user(self.company, "sales", email="other-rep@x.test")

        def gen(company):
            return [ReminderSpec(key="mine", kind="test", roles=["sales_manager"],
                                 users=[rep.pk], title="Only mine", explain="e", impact="i",
                                 recommendation="r", basis="b")]
        registry.REMINDERS.append(gen)
        try:
            reminders.generate(self.company)
        finally:
            registry.REMINDERS.remove(gen)
        self.assertEqual(len(reminders.for_user(rep, self.company)), 1)
        self.assertEqual(len(reminders.for_user(self.users["sales_manager"], self.company)), 1)
        self.assertEqual(reminders.for_user(other, self.company), [])
        self.assertTrue(rep.notifications.filter(message__contains="Only mine").exists())
        self.assertFalse(other.notifications.exists())


class SeedTests(TestCase):
    def test_seed_demo_runs_twice(self):
        from django.core.management import call_command
        from io import StringIO

        call_command("seed_demo", stdout=StringIO())
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(Company.objects.count(), 1)
