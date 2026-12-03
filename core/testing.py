"""Helpers for tests in every app.

    from core.testing import FoundationTestCase

    class MyTests(FoundationTestCase):
        def test_screen(self):
            c = self.client_for("sales")
            self.assertEqual(c.get("/contacts/").status_code, 200)
"""
from django.test import Client, TestCase

from core import registry
from core.models import Company, Country, Currency, Role, Uom, UomCategory, User
from core.setup import sync_roles

PASSWORD = "Testing2026pass"


def make_company(name="Test Animal Health", country_code="EG", currency_code="EGP"):
    cur, _ = Currency.objects.get_or_create(code=currency_code, defaults={"name": currency_code})
    country, _ = Country.objects.get_or_create(code=country_code,
                                               defaults={"name": country_code, "currency": cur})
    return Company.objects.create(name=name, country=country, currency=cur)


def make_user(company, *roles, email=None, **extra):
    email = email or f"{'-'.join(roles) or 'user'}@{company.pk}.test"
    user = User.objects.create_user(email, PASSWORD, default_company=company, **extra)
    user.companies.add(company)
    user.roles.set(Role.objects.filter(code__in=roles))
    return user


class FoundationTestCase(TestCase):
    """A company, one user per registered role, and a unit of measure."""

    @classmethod
    def setUpTestData(cls):
        sync_roles()
        cls.company = make_company()
        cls.users = {code: make_user(cls.company, code) for code in registry.ROLES}
        cat = UomCategory.objects.create(name="Unit")
        cls.unit = Uom.objects.create(category=cat, name="Unit")

    def client_for(self, role):
        c = Client()
        c.force_login(self.users[role])
        return c

    def assert_nav_pages_render(self, section_keys=None, language=None):
        """Every menu link each role can see answers 200 (``language``: "ar"
        to check the Arabic, right-to-left interface)."""
        from django.conf import settings
        from django.urls import reverse

        for role, user in self.users.items():
            c = self.client_for(role)
            if language:
                c.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            for section in registry.NAV.values():
                if section_keys and section.key not in section_keys:
                    continue
                for item in section.items:
                    if item.roles and not user.has_role(*item.roles):
                        continue
                    url = reverse(item.url_name)
                    with self.subTest(role=role, url=url, language=language):
                        self.assertEqual(c.get(url).status_code, 200)
