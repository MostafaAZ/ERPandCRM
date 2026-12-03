from datetime import timedelta

from django.utils import timezone

from contacts.models import LicenceType, Partner, PartnerLicence
from core.testing import FoundationTestCase, make_company


class ContactTests(FoundationTestCase):
    def setUp(self):
        self.trade = LicenceType.objects.create(name="Trading licence", required_to_buy=True)
        self.farm = Partner.objects.create(company=self.company, name="Farm", is_customer=True)

    def licence(self, days, status=PartnerLicence.VERIFIED):
        return PartnerLicence.objects.create(
            partner=self.farm, licence_type=self.trade, number="L1", status=status,
            expiry_date=timezone.localdate() + timedelta(days=days))

    def test_needs_verified_in_date_licence(self):
        self.assertFalse(self.farm.can_buy_regulated())
        self.licence(10, PartnerLicence.PENDING)
        self.assertFalse(self.farm.can_buy_regulated())
        PartnerLicence.objects.all().delete()
        self.licence(-1)
        self.assertFalse(self.farm.can_buy_regulated())
        PartnerLicence.objects.all().delete()
        self.licence(10)
        self.assertTrue(self.farm.can_buy_regulated())

    def test_person_uses_company_licence(self):
        self.licence(10)
        vet = Partner.objects.create(company=self.company, name="Dr X", parent=self.farm,
                                     is_company=False)
        self.assertTrue(vet.can_buy_regulated())
        self.assertEqual(str(vet), "Farm, Dr X")

    def test_create_and_scope(self):
        c = self.client_for("sales")
        r = c.post("/contacts/new/", {"name": "New Clinic", "is_company": "on",
                                      "is_customer": "on", "is_active": "on"})
        p = Partner.objects.get(name="New Clinic")
        self.assertRedirects(r, f"/contacts/{p.pk}/", fetch_redirect_response=False)
        self.assertEqual(p.company, self.company)
        other = make_company("Other Co")
        hidden = Partner.objects.create(company=other, name="Hidden")
        self.assertEqual(c.get(f"/contacts/{hidden.pk}/").status_code, 404)
        self.assertNotContains(c.get("/contacts/"), "Hidden")

    def test_licence_edit_resets_verification_and_verify(self):
        lic = self.licence(100)
        c = self.client_for("sales")
        c.post(f"/contacts/{self.farm.pk}/licences/{lic.pk}/", {
            "licence_type": self.trade.pk, "number": "L2",
            "expiry_date": (timezone.localdate() + timedelta(days=200)).isoformat()})
        lic.refresh_from_db()
        self.assertEqual(lic.status, PartnerLicence.PENDING)
        self.assertEqual(c.post(f"/contacts/licences/{lic.pk}/verify/",
                                {"decision": "verified"}).status_code, 403)
        self.client_for("regulatory").post(f"/contacts/licences/{lic.pk}/verify/",
                                           {"decision": "verified"})
        lic.refresh_from_db()
        self.assertEqual(lic.status, PartnerLicence.VERIFIED)

    def test_expiring_licence_reminder(self):
        from contacts.hooks import licence_reminders
        self.licence(5)
        specs = licence_reminders(self.company)
        self.assertEqual(len(specs), 1)
        self.assertIn("expires in 5 days", specs[0].title)

    def test_search(self):
        r = self.client_for("sales").get("/search/?q=Far")
        self.assertContains(r, "/contacts/%d/" % self.farm.pk)
