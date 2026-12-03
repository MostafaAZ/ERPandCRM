from datetime import timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

from contacts.models import LicenceType, Partner, PartnerLicence
from core.models import RegulatoryAuthority, Species
from core.testing import FoundationTestCase
from products.models import (Product, ProductCategory, ProductRegistration, ProductSpecies,
                             StorageCondition)


class ProductTests(FoundationTestCase):
    def setUp(self):
        self.cat = ProductCategory.objects.create(name="Vaccines", is_regulated=True)
        self.free = ProductCategory.objects.create(name="Disinfectants", is_regulated=False)
        self.vaccine = Product.objects.create(
            company=self.company, sku="V1", name="Vaccine", category=self.cat, uom=self.unit,
            storage=StorageCondition.REFRIGERATED, min_shelf_life_on_sale_days=90)
        self.customer = Partner.objects.create(company=self.company, name="Farm",
                                               is_customer=True, country=self.company.country)
        self.trade = LicenceType.objects.create(name="Trading licence", required_to_buy=True)

    def register(self, days=365, status=ProductRegistration.ACTIVE):
        return ProductRegistration.objects.create(
            product=self.vaccine, country=self.company.country, registration_no="R1",
            status=status, expiry_date=timezone.localdate() + timedelta(days=days))

    def test_registration_rules(self):
        self.assertFalse(self.vaccine.is_registered_in(self.company.country))
        self.register(-1)
        self.assertFalse(self.vaccine.is_registered_in(self.company.country))
        ProductRegistration.objects.update(expiry_date=timezone.localdate())
        self.assertTrue(self.vaccine.is_registered_in(self.company.country))
        ProductRegistration.objects.update(status=ProductRegistration.SUSPENDED)
        self.assertFalse(self.vaccine.is_registered_in(self.company.country))

    def test_unregulated_needs_no_registration(self):
        p = Product.objects.create(company=self.company, sku="D1", name="Disinfectant",
                                   category=self.free, uom=self.unit)
        self.assertTrue(p.is_registered_in(self.company.country))
        self.assertEqual(p.sale_blockers(self.customer), [])

    def test_sale_blockers(self):
        blockers = self.vaccine.sale_blockers(self.customer)
        self.assertEqual(len(blockers), 3)  # registration, licence, cold chain
        self.register()
        PartnerLicence.objects.create(partner=self.customer, licence_type=self.trade,
                                      number="L", status=PartnerLicence.VERIFIED,
                                      expiry_date=timezone.localdate() + timedelta(days=30))
        self.customer.cold_chain_capable = True
        self.customer.save()
        self.assertEqual(self.vaccine.sale_blockers(self.customer), [])
        short = timezone.localdate() + timedelta(days=30)
        self.assertEqual(len(self.vaccine.sale_blockers(self.customer, expiry_date=short)), 1)

    def test_withdrawal(self):
        cattle = Species.objects.create(name="Cattle")
        sheep = Species.objects.create(name="Sheep")
        ProductSpecies.objects.create(product=self.vaccine, species=cattle, meat_days=21,
                                      milk_days=3)
        ProductSpecies.objects.create(product=self.vaccine, species=sheep, meat_days=28)
        self.assertEqual(self.vaccine.max_withdrawal_days("meat"), 28)
        self.assertEqual(self.vaccine.max_withdrawal_days("milk"), 3)
        self.assertIsNone(self.vaccine.max_withdrawal_days("eggs"))

    def test_clean(self):
        p = Product(company=self.company, sku="S", name="Svc", category=self.free,
                    uom=self.unit, product_type=Product.SERVICE, tracking=Product.LOT)
        with self.assertRaises(ValidationError):
            p.clean()

    def test_create_with_species_formset(self):
        cattle = Species.objects.create(name="Cattle")
        c = self.client_for("procurement")
        data = {"sku": "N1", "name": "New", "product_type": "goods", "category": self.cat.pk,
                "uom": self.unit.pk, "list_price": "10", "standard_cost": "5",
                "tracking": "lot", "use_expiry": "on", "storage": "ambient", "is_active": "on",
                "ing-TOTAL_FORMS": "1", "ing-INITIAL_FORMS": "0",
                "ing-0-substance": "Amoxicillin", "ing-0-strength": "150 mg/ml",
                "sp-TOTAL_FORMS": "1", "sp-INITIAL_FORMS": "0",
                "sp-0-species": cattle.pk, "sp-0-meat_days": "14"}
        r = c.post("/products/new/", data)
        p = Product.objects.get(sku="N1")
        self.assertRedirects(r, f"/products/{p.pk}/", fetch_redirect_response=False)
        self.assertEqual(p.ingredients.get().substance, "Amoxicillin")
        self.assertEqual(p.max_withdrawal_days(), 14)
        r = c.post("/products/new/", data)
        self.assertContains(r, "already uses this reference")

    def test_registration_screens_need_regulatory(self):
        url = f"/products/{self.vaccine.pk}/registrations/new/"
        self.assertEqual(self.client_for("sales").get(url).status_code, 403)
        auth = RegulatoryAuthority.objects.create(country=self.company.country, code="EDA",
                                                  name="EDA")
        r = self.client_for("regulatory").post(url, {
            "country": self.company.country.pk, "authority": auth.pk,
            "registration_no": "EG-1", "status": "active"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(self.vaccine.is_registered_in(self.company.country))

    def test_registration_reminder(self):
        from products.hooks import registration_reminders
        self.register(10)
        self.assertEqual(len(registration_reminders(self.company)), 1)
