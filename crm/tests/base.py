"""Shared fixtures for CRM tests. All names are fictional."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from contacts.models import Partner, PartnerType
from core.models import ReasonCode, Region, Species
from core.testing import FoundationTestCase, make_user
from products.models import Product, ProductCategory

from crm import services
from crm.models import (ActivityType, AssignmentRule, ProductLine, SalesTeam, Stage,
                        TeamMember)


class CrmTestCase(FoundationTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        c = cls.company
        cls.sharqia = Region.objects.create(country=c.country, name="Sharqia")
        cls.giza = Region.objects.create(country=c.country, name="Giza")
        cls.broilers = Species.objects.create(name="Broilers", group=Species.POULTRY)
        cls.farm_type = PartnerType.objects.create(code="poultry-farm", name="Poultry farm")
        cls.mill_type = PartnerType.objects.create(code="feed-mill", name="Feed mill")
        cls.vaccines = ProductCategory.objects.create(name="Vaccines")
        cls.additives = ProductCategory.objects.create(name="Feed additives",
                                                       is_regulated=False)
        cls.vaccine = Product.objects.create(company=c, sku="T-VAC", name="Test ND vaccine",
                                             category=cls.vaccines, uom=cls.unit,
                                             list_price=Decimal("500"))
        cls.premix = Product.objects.create(company=c, sku="T-PMX", name="Test premix",
                                            category=cls.additives, uom=cls.unit,
                                            list_price=Decimal("80"))
        cls.vm = ProductLine.objects.create(company=c, name="Vaccines and medicaments",
                                            code="vm")
        cls.vm.categories.set([cls.vaccines])
        cls.fa = ProductLine.objects.create(company=c, name="Feed additives", code="fa")
        cls.fa.categories.set([cls.additives])
        cls.manager = cls.users["sales_manager"]
        cls.rep1 = cls.users["sales"]
        cls.rep2 = make_user(c, "sales", email="rep2@crm.test", first_name="Second")
        cls.feed_rep = make_user(c, "sales", email="feed@crm.test", first_name="Feed")
        cls.vm_team = SalesTeam.objects.create(company=c, name="VM team", product_line=cls.vm,
                                               leader=cls.manager)
        cls.fa_team = SalesTeam.objects.create(company=c, name="FA team", product_line=cls.fa,
                                               leader=cls.manager)
        m = TeamMember.objects.create(team=cls.vm_team, user=cls.rep1)
        m.regions.set([cls.sharqia])
        m = TeamMember.objects.create(team=cls.vm_team, user=cls.rep2)
        m.regions.set([cls.sharqia, cls.giza])
        TeamMember.objects.create(team=cls.fa_team, user=cls.feed_rep)
        cls.stages = [Stage.objects.create(company=c, name=n, sequence=i * 10, probability=p,
                                           is_won=w)
                      for i, (n, p, w) in enumerate([("New", 10, False),
                                                     ("Proposal", 50, False),
                                                     ("Won", 100, True)])]
        cls.fa_stages = [Stage.objects.create(company=c, team=cls.fa_team, name=n,
                                              sequence=i * 10, probability=p, is_won=w)
                         for i, (n, p, w) in enumerate([("Trial", 30, False),
                                                        ("Won", 100, True)])]
        r = AssignmentRule.objects.create(company=c, name="Delta vaccines", sequence=10,
                                          product_line=cls.vm, team=cls.vm_team)
        r.regions.set([cls.sharqia, cls.giza])
        AssignmentRule.objects.create(company=c, name="Feed", sequence=20,
                                      product_line=cls.fa, team=cls.fa_team)
        cls.price, _ = ReasonCode.objects.get_or_create(kind="lost-reason", code="price",
                                                        defaults={"label": "Price"})
        cls.visit = ActivityType.objects.create(company=c, name="Visit", category="visit",
                                                default_days=1)
        cls.call = ActivityType.objects.create(company=c, name="Call", category="call")
        cls.visit.next_type = cls.call
        cls.visit.save()
        cls.offer = ActivityType.objects.create(company=c, name="Near-expiry offer",
                                                category="offer")
        cls.farm = Partner.objects.create(company=c, name="Test Poultry Farm", is_company=True,
                                          is_customer=True, partner_type=cls.farm_type,
                                          region=cls.sharqia, phone="+20 100 111 2222",
                                          latitude=Decimal("30.58"), longitude=Decimal("31.50"))

    def lead(self, auto_assign=False, actor=None, **kw):
        kw.setdefault("name", "Test enquiry")
        return services.create_lead(self.company, actor or self.manager, None, auto_assign,
                                    **kw)

    def days_ago(self, n):
        return timezone.now() - timedelta(days=n)
