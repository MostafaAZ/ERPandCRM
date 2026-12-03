"""Load reference data and a fictional demo company.

    python manage.py seed_demo            # add what is missing
    python manage.py seed_demo --reset    # wipe the database first

Every name here is invented. Apps add their own demo data with
``registry.register_seed``; those seeders run after the foundation data.
"""
from datetime import date, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core import registry
from core.models import (Company, Country, Currency, ExchangeRate, ReasonCode, Region,
                         RegulatoryAuthority, Species, Uom, UomCategory, User)
from core.setup import sync_roles

DEMO_PASSWORD = "Demo2026pass"
DEMO_DOMAIN = "demo.example"

CURRENCIES = [("EGP", "Egyptian Pound", "E£"), ("USD", "US Dollar", "$"),
              ("EUR", "Euro", "€"), ("SAR", "Saudi Riyal", "SR"),
              ("AED", "UAE Dirham", "AED"), ("KWD", "Kuwaiti Dinar", "KD"),
              ("JOD", "Jordanian Dinar", "JD"), ("GBP", "Pound Sterling", "£"),
              ("CNY", "Chinese Yuan", "¥"), ("INR", "Indian Rupee", "₹")]
COUNTRIES = [("EG", "Egypt", "مصر", "EGP"), ("SA", "Saudi Arabia", "السعودية", "SAR"),
             ("AE", "United Arab Emirates", "الإمارات", "AED"),
             ("KW", "Kuwait", "الكويت", "KWD"), ("JO", "Jordan", "الأردن", "JOD"),
             ("IQ", "Iraq", "العراق", "USD"), ("SD", "Sudan", "السودان", "USD"),
             ("LY", "Libya", "ليبيا", "USD"), ("DE", "Germany", "ألمانيا", "EUR"),
             ("NL", "Netherlands", "هولندا", "EUR"), ("FR", "France", "فرنسا", "EUR"),
             ("ES", "Spain", "إسبانيا", "EUR"), ("GB", "United Kingdom", "المملكة المتحدة", "GBP"),
             ("US", "United States", "الولايات المتحدة", "USD"),
             ("CN", "China", "الصين", "CNY"), ("IN", "India", "الهند", "INR")]
EG_REGIONS = [("Cairo", "القاهرة"), ("Giza", "الجيزة"), ("Alexandria", "الإسكندرية"),
              ("Qalyubia", "القليوبية"), ("Sharqia", "الشرقية"), ("Dakahlia", "الدقهلية"),
              ("Gharbia", "الغربية"), ("Monufia", "المنوفية"), ("Beheira", "البحيرة"),
              ("Kafr El Sheikh", "كفر الشيخ"), ("Ismailia", "الإسماعيلية"),
              ("Fayoum", "الفيوم"), ("Beni Suef", "بني سويف"), ("Minya", "المنيا"),
              ("Assiut", "أسيوط"), ("Sohag", "سوهاج"), ("Damietta", "دمياط")]
SPECIES = [("Broilers", "دجاج التسمين", "poultry", True), ("Layers", "الدجاج البياض", "poultry", True),
           ("Turkeys", "الرومي", "poultry", True), ("Ducks", "البط", "poultry", True),
           ("Dairy cattle", "أبقار الحليب", "ruminant", True),
           ("Beef cattle", "أبقار اللحم", "ruminant", True),
           ("Buffalo", "الجاموس", "ruminant", True), ("Sheep", "الأغنام", "ruminant", True),
           ("Goats", "الماعز", "ruminant", True), ("Camels", "الإبل", "ruminant", True),
           ("Horses", "الخيول", "equine", False), ("Dogs", "الكلاب", "companion", False),
           ("Cats", "القطط", "companion", False), ("Fish", "الأسماك", "aquaculture", True),
           ("Shrimp", "الجمبري", "aquaculture", True)]
UOMS = {
    "Unit": [("Unit", "reference", 1), ("Box of 10", "bigger", 10), ("Carton of 50", "bigger", 50)],
    "Volume": [("Litre", "reference", 1), ("ml", "smaller", 1000)],
    "Weight": [("kg", "reference", 1), ("g", "smaller", 1000), ("Tonne", "bigger", 1000)],
    "Doses": [("Dose", "reference", 1), ("1000 doses", "bigger", 1000)],
}
REASONS = [
    ("count-variance", "damaged", "Damaged in storage"),
    ("count-variance", "miscount", "Previous miscount"),
    ("count-variance", "theft", "Missing / suspected theft"),
    ("write-off", "expired", "Expired"),
    ("write-off", "failed-qa", "Failed quality inspection"),
    ("write-off", "cold-chain-break", "Cold-chain break"),
    ("write-off", "recall", "Product recall"),
    ("lost-reason", "price", "Price too high"),
    ("lost-reason", "competitor", "Chose a competitor"),
    ("lost-reason", "no-stock", "Product not available"),
    ("lost-reason", "no-budget", "No budget this season"),
]

USERS = [  # email local part, first, last, role codes, job title
    ("admin", "Amira", "Hassan", ["admin"], "System Administrator"),
    ("ceo", "Karim", "Farouk", ["management"], "Chief Executive Officer"),
    ("gm", "Nadia", "Saleh", ["gm"], "General Manager"),
    ("finance", "Omar", "Mansour", ["finance"], "Finance Officer"),
    ("accountant", "Hoda", "Ibrahim", ["accountant"], "Accountant"),
    ("salesmgr", "Tarek", "Youssef", ["sales_manager"], "Sales Manager"),
    ("sales", "Mona", "Adel", ["sales"], "Sales Representative – Poultry"),
    ("sales2", "Ahmed", "Kamal", ["sales"], "Sales Representative – Ruminants"),
    ("procurement", "Laila", "Fathy", ["procurement"], "Procurement Officer"),
    ("warehouse", "Sherif", "Nabil", ["warehouse"], "Warehouse Officer"),
    ("inventory", "Rania", "Samir", ["inventory"], "Inventory Controller"),
    ("qa", "Yasmin", "Zaki", ["qa"], "QA Officer"),
    ("regulatory", "Hany", "Mostafa", ["regulatory"], "Regulatory Affairs Officer"),
]

PARTNER_TYPES = [("vet-clinic", "Veterinary clinic", "عيادة بيطرية"),
                 ("poultry-farm", "Poultry farm", "مزرعة دواجن"),
                 ("dairy-farm", "Dairy farm", "مزرعة ألبان"),
                 ("beef-farm", "Beef / fattening farm", "مزرعة تسمين"),
                 ("aqua-farm", "Fish farm", "مزرعة سمكية"),
                 ("feed-mill", "Feed mill", "مصنع أعلاف"),
                 ("distributor", "Distributor", "موزع"),
                 ("pharmacy", "Veterinary pharmacy", "صيدلية بيطرية"),
                 ("integrator", "Integrated producer", "شركة متكاملة"),
                 ("government", "Government veterinary service", "جهة حكومية"),
                 ("manufacturer", "Manufacturer", "شركة مصنعة")]
DOSAGE_FORMS = ["Injectable solution", "Injectable suspension", "Lyophilised vaccine",
                "Oral solution", "Oral powder", "Water-soluble powder", "Premix",
                "Bolus", "Pour-on", "Spray", "Intramammary", "Tablet"]


class Command(BaseCommand):
    help = "Load reference data and a fictional demo company with users, contacts and products."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Flush the database first.")

    def handle(self, *args, **opts):
        if opts["reset"]:
            call_command("flush", interactive=False, verbosity=0)
        with transaction.atomic():
            sync_roles()
            ref = self.reference_data()
            company = self.company(ref)
            users = self.users(company)
            self.contacts(company, ref, users)
            self.products(company, ref)
        for order, fn in registry.SEEDERS:
            with transaction.atomic():
                fn(company, self.stdout)
        from core.reminders import generate
        generate(company, notify=False)
        self.stdout.write(self.style.SUCCESS(
            f"Demo data ready. Log in as admin@{DEMO_DOMAIN} (or any role, e.g. "
            f"sales@{DEMO_DOMAIN}) with password {DEMO_PASSWORD}."))

    # ------------------------------------------------------------------
    def reference_data(self):
        cur = {}
        for code, name, symbol in CURRENCIES:
            cur[code], _ = Currency.objects.get_or_create(code=code, defaults={
                "name": name, "symbol": symbol, "decimal_places": 3 if code in ("KWD", "JOD")
                else 2})
        countries = {}
        for code, name, name_ar, ccy in COUNTRIES:
            countries[code], _ = Country.objects.get_or_create(code=code, defaults={
                "name": name, "name_ar": name_ar, "currency": cur[ccy]})
        eg = countries["EG"]
        regions = {}
        for name, name_ar in EG_REGIONS:
            regions[name], _ = Region.objects.get_or_create(country=eg, name=name,
                                                            defaults={"name_ar": name_ar})
        species = {}
        for name, name_ar, group, food in SPECIES:
            species[name], _ = Species.objects.get_or_create(name=name, defaults={
                "name_ar": name_ar, "group": group, "is_food_producing": food})
        uoms = {}
        for cat_name, units in UOMS.items():
            cat, _ = UomCategory.objects.get_or_create(name=cat_name)
            for name, kind, ratio in units:
                uoms[name], _ = Uom.objects.get_or_create(category=cat, name=name, defaults={
                    "uom_type": kind, "ratio": Decimal(ratio)})
        auth = {}
        for code, name in [("EDA", "Egyptian Drug Authority"),
                           ("GOVS", "General Organization for Veterinary Services")]:
            auth[code], _ = RegulatoryAuthority.objects.get_or_create(
                country=eg, code=code, defaults={"name": name})
        for kind, code, label in REASONS:
            ReasonCode.objects.get_or_create(kind=kind, code=code, defaults={"label": label})
        return {"cur": cur, "countries": countries, "regions": regions, "species": species,
                "uoms": uoms, "auth": auth}

    def company(self, ref):
        company, created = Company.objects.get_or_create(name="Nile Delta Animal Health (Demo)",
                                                         defaults={
            "legal_name": "Nile Delta Animal Health S.A.E. (fictional)",
            "country": ref["countries"]["EG"], "currency": ref["cur"]["EGP"],
            "tax_id": "000-000-000", "address": "10 Demo Street, Nasr City, Cairo",
            "phone": "+20 2 0000 0000", "email": f"info@{DEMO_DOMAIN}"})
        today = timezone.localdate()
        for code, rate in [("USD", "48.50"), ("EUR", "52.80"), ("SAR", "12.93")]:
            ExchangeRate.objects.get_or_create(company=company, currency=ref["cur"][code],
                                               date=today, defaults={"rate": Decimal(rate)})
        return company

    def users(self, company):
        from core.models import Role

        out = {}
        for local, first, last, roles, title in USERS:
            email = f"{local}@{DEMO_DOMAIN}"
            user = User.objects.filter(email=email).first()
            if user is None:
                user = User.objects.create_user(email, DEMO_PASSWORD, first_name=first,
                                                last_name=last, job_title=title,
                                                default_company=company)
            user.companies.add(company)
            user.roles.set(Role.objects.filter(code__in=roles))
            out[local] = user
        sales_regions = Region.objects.filter(name__in=["Sharqia", "Dakahlia", "Qalyubia",
                                                        "Gharbia"])
        out["sales"].regions.set(sales_regions)
        out["sales2"].regions.set(Region.objects.filter(name__in=["Beheira", "Alexandria",
                                                                  "Kafr El Sheikh", "Giza"]))
        return out

    def contacts(self, company, ref, users):
        from contacts.models import LicenceType, Partner, PartnerLicence, PartnerType, PartnerTag

        types = {}
        for code, name, name_ar in PARTNER_TYPES:
            types[code], _ = PartnerType.objects.get_or_create(code=code, defaults={
                "name": name, "name_ar": name_ar})
        for name, color in [("Key account", "primary"), ("New", "success"),
                            ("Credit hold", "danger"), ("Tender", "warning")]:
            PartnerTag.objects.get_or_create(name=name, defaults={"color": color})
        trade, _ = LicenceType.objects.get_or_create(name="Veterinary trading licence", defaults={
            "authority": ref["auth"]["GOVS"], "required_to_buy": True})
        LicenceType.objects.get_or_create(name="Commercial register", defaults={
            "has_expiry": True})
        LicenceType.objects.get_or_create(name="Tax card", defaults={"has_expiry": False})
        if Partner.objects.for_company(company).exists():
            return
        today = timezone.localdate()
        eg = ref["countries"]["EG"]
        R, S = ref["regions"], ref["species"]
        customers = [
            # name, type, region, species, herd, cold chain, salesperson, licence days left
            ("Golden Wing Poultry Farms", "poultry-farm", "Sharqia", ["Broilers"], 120000,
             True, "sales", 300),
            ("Al Amal Layer Farm", "poultry-farm", "Dakahlia", ["Layers"], 45000, True,
             "sales", 20),
            ("Green Valley Dairy", "dairy-farm", "Beheira", ["Dairy cattle", "Buffalo"], 850,
             True, "sales2", 400),
            ("Delta Fattening Co.", "beef-farm", "Kafr El Sheikh", ["Beef cattle"], 1200,
             False, "sales2", 200),
            ("Happy Paws Veterinary Clinic", "vet-clinic", "Cairo", ["Dogs", "Cats"], None,
             True, "sales2", 150),
            ("El Nour Veterinary Pharmacy", "pharmacy", "Qalyubia",
             ["Broilers", "Sheep", "Goats"], None, True, "sales", 90),
            ("Lake Fish Farms", "aqua-farm", "Kafr El Sheikh", ["Fish"], None, False,
             "sales2", None),
            ("Sunrise Feed Mill", "feed-mill", "Gharbia", ["Broilers", "Layers"], None, False,
             "sales", 500),
            ("Upper Egypt Vet Distributors", "distributor", "Assiut",
             ["Broilers", "Sheep", "Beef cattle"], None, True, None, -10),
        ]
        for name, t, region, sp, herd, cold, rep, days in customers:
            p = Partner.objects.create(
                company=company, name=name, partner_type=types[t], is_customer=True,
                region=R[region], country=eg, city=region, herd_size=herd,
                cold_chain_capable=cold, salesperson=users.get(rep) if rep else None,
                phone="+20 100 000 0000", email=f"contact@{name.split()[0].lower()}.example")
            p.species.set([S[x] for x in sp])
            Partner.objects.create(company=company, parent=p, is_company=False,
                                   name="Dr. " + ["Samy Aziz", "Mai Gamal", "Walid Reda"][
                                       len(name) % 3], job_title="Farm veterinarian",
                                   is_customer=True)
            if days is not None:
                PartnerLicence.objects.create(
                    partner=p, licence_type=trade, number=f"VTL-{p.pk:05d}",
                    issue_date=today - timedelta(days=700),
                    expiry_date=today + timedelta(days=days),
                    status=PartnerLicence.VERIFIED, verified_by=users["regulatory"],
                    verified_at=timezone.now())
        PartnerLicence.objects.create(
            partner=Partner.objects.get(company=company, name="Lake Fish Farms"),
            licence_type=trade, number="VTL-PENDING-1", expiry_date=today + timedelta(days=700))
        vendors = [("Euro Vaccines GmbH (fictional)", "DE"), ("Iberia Animal Pharma S.L. "
                   "(fictional)", "ES"), ("Shanghai Feed Additives Ltd (fictional)", "CN"),
                   ("Cairo Vet Packaging Co.", "EG")]
        for name, cc in vendors:
            Partner.objects.create(company=company, name=name, is_vendor=True,
                                   partner_type=types["manufacturer"],
                                   country=ref["countries"][cc], email="sales@vendor.example")

    def products(self, company, ref):
        from contacts.models import Partner
        from products.models import (DosageForm, Product, ProductCategory, ProductIngredient,
                                     ProductRegistration, ProductSpecies, StorageCondition)

        forms = {n: DosageForm.objects.get_or_create(name=n)[0] for n in DOSAGE_FORMS}
        cats = {}
        for name, regulated, expiring in [("Vaccines", True, True),
                                          ("Pharmaceuticals", True, True),
                                          ("Feed additives", True, True),
                                          ("Disinfectants", False, True),
                                          ("Equipment", False, False)]:
            cats[name], _ = ProductCategory.objects.get_or_create(
                name=name, parent=None, defaults={"is_regulated": regulated,
                                                  "is_expiring": expiring})
        for parent, child in [("Vaccines", "Poultry vaccines"), ("Vaccines", "Ruminant vaccines"),
                              ("Pharmaceuticals", "Antibiotics"),
                              ("Pharmaceuticals", "Antiparasitics"),
                              ("Feed additives", "Vitamins and minerals")]:
            cats[child], _ = ProductCategory.objects.get_or_create(
                name=child, parent=cats[parent], defaults={"is_regulated": True})
        if Product.objects.for_company(company).exists():
            return
        U, S = ref["uoms"], ref["species"]
        vendor = {p.country.code: p for p in Partner.objects.for_company(company).filter(
            is_vendor=True).select_related("country")}
        today = timezone.localdate()
        items = [
            # sku, name, category, uom, price, cost, storage, form, shelf days, vendor,
            # species [(name, meat, milk, eggs)], ingredients, registration days left
            ("VAC-ND-1000", "Newcastle Disease Live Vaccine (fictional)", "Poultry vaccines",
             "1000 doses", 420, 260, StorageCondition.REFRIGERATED, "Lyophilised vaccine",
             540, "DE", [("Broilers", 0, None, 0), ("Layers", 0, None, 0)],
             [("Newcastle disease virus, live", "10^6 EID50/dose")], 400),
            ("VAC-IB-1000", "Infectious Bronchitis Vaccine (fictional)", "Poultry vaccines",
             "1000 doses", 380, 230, StorageCondition.REFRIGERATED, "Lyophilised vaccine", 540,
             "DE", [("Broilers", 0, None, 0)], [("IB virus, live", "10^3.5 EID50/dose")], 45),
            ("VAC-FMD-50", "Foot-and-Mouth Disease Vaccine (fictional)", "Ruminant vaccines",
             "Dose", 35, 21, StorageCondition.REFRIGERATED, "Injectable suspension", 365, "ES",
             [("Dairy cattle", 0, 0, None), ("Beef cattle", 0, None, None),
              ("Sheep", 0, None, None)], [("FMD virus, inactivated", "≥6 PD50")], 300),
            ("ANT-OXY-100", "Oxytetracycline 20% LA Injection (fictional)", "Antibiotics",
             "Unit", 95, 55, StorageCondition.AMBIENT, "Injectable solution", 1095, "ES",
             [("Beef cattle", 28, 7, None), ("Sheep", 28, 7, None)],
             [("Oxytetracycline", "200 mg/ml")], 700),
            ("ANT-ENR-1L", "Enrofloxacin 10% Oral Solution (fictional)", "Antibiotics",
             "Litre", 610, 380, StorageCondition.AMBIENT, "Oral solution", 730, "ES",
             [("Broilers", 7, None, None)], [("Enrofloxacin", "100 mg/ml")], 500),
            ("APR-IVM-50", "Ivermectin 1% Injection (fictional)", "Antiparasitics", "Unit",
             140, 80, StorageCondition.AMBIENT, "Injectable solution", 1095, "ES",
             [("Beef cattle", 49, None, None), ("Sheep", 42, None, None)],
             [("Ivermectin", "10 mg/ml")], None),
            ("FAD-VIT-1KG", "Multivitamin Water-Soluble Powder (fictional)",
             "Vitamins and minerals", "kg", 260, 150, StorageCondition.AMBIENT,
             "Water-soluble powder", 730, "CN", [("Broilers", 0, None, 0),
                                                ("Layers", 0, None, 0)],
             [("Vitamin A", "10 MIU/kg"), ("Vitamin D3", "2 MIU/kg"), ("Vitamin E", "5 g/kg")],
             600),
            ("FAD-TOX-25", "Mycotoxin Binder Premix (fictional)", "Feed additives", "kg",
             95, 52, StorageCondition.AMBIENT, "Premix", 540, "CN",
             [("Broilers", None, None, None), ("Dairy cattle", None, None, None)],
             [("Bentonite clay", "")], 800),
            ("DIS-GLU-5L", "Glutaraldehyde Farm Disinfectant (fictional)", "Disinfectants",
             "Litre", 180, 100, StorageCondition.AMBIENT, None, 730, "EG", [],
             [("Glutaraldehyde", "15%")], None),
        ]
        for (sku, name, cat, uom, price, cost, storage, form, shelf, vcc, species, ingr,
             reg_days) in items:
            p = Product.objects.create(
                company=company, sku=sku, name=name, category=cats[cat], uom=U[uom],
                list_price=Decimal(price), standard_cost=Decimal(cost), storage=storage,
                dosage_form=forms.get(form), shelf_life_days=shelf,
                min_shelf_life_on_receipt_days=int(shelf * 0.6),
                min_shelf_life_on_sale_days=90 if cats[cat].is_regulated else 30,
                prescription_only=cat in ("Antibiotics",), manufacturer=vendor.get(vcc),
                country_of_origin=ref["countries"][vcc],
                pack_size={"1000 doses": "Vial of 1000 doses", "Unit": "100 ml vial",
                           "Litre": "1 L bottle", "kg": "1 kg bag", "Dose": "50-dose vial"}[uom])
            for sp, meat, milk, eggs in species:
                ProductSpecies.objects.create(product=p, species=S[sp], meat_days=meat,
                                              milk_days=milk, egg_days=eggs)
            for substance, strength in ingr:
                ProductIngredient.objects.create(product=p, substance=substance,
                                                 strength=strength)
            if reg_days is not None:
                ProductRegistration.objects.create(
                    product=p, country=ref["countries"]["EG"],
                    authority=ref["auth"]["EDA" if "Vaccine" not in name else "GOVS"],
                    registration_no=f"EG-{sku}", issue_date=date(today.year - 3, 1, 15),
                    expiry_date=today + timedelta(days=reg_days))
        Product.objects.create(company=company, sku="EQP-SYR-AUTO",
                               name="Automatic Syringe 5 ml (fictional)",
                               category=cats["Equipment"], uom=U["Unit"], list_price=750,
                               standard_cost=420, tracking=Product.NONE, use_expiry=False,
                               manufacturer=vendor.get("EG"), pack_size="1 unit")
