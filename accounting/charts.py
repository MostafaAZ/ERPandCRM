"""Chart-of-accounts templates. A template lists accounts, taxes and journals
and says which account plays which role in ``AccountingSettings``.

Our own simple numbering: 1 assets, 2 liabilities, 3 equity, 4 revenue,
5 cost of sales, 6 expenses, 7 other income and expenses.
"""
from decimal import Decimal

A = "Account"

GENERIC_ACCOUNTS = [
    # code, name, Arabic name, type, reconcile, role in settings
    ("1100", "Bank", "البنك", "bank", False, None),
    ("1110", "Cash on hand", "النقدية بالخزينة", "cash", False, None),
    ("1190", "Bank suspense", "حساب وسيط البنك", "current_asset", False, "bank_suspense"),
    ("1200", "Trade receivables", "العملاء", "receivable", True, "receivable"),
    ("1210", "Other receivables", "مدينون آخرون", "receivable", True, None),
    ("1300", "Stock valuation", "المخزون", "current_asset", False, "stock"),
    ("1310", "Goods in transit", "بضاعة بالطريق", "current_asset", False, None),
    ("1320", "Landed costs to allocate", "تكاليف استيراد تحت التوزيع", "current_asset",
     False, "landed_cost"),
    ("1400", "Input VAT", "ضريبة القيمة المضافة على المشتريات", "current_asset", False,
     "input_vat"),
    ("1410", "Prepayments to vendors", "دفعات مقدمة للموردين", "prepayment", False, None),
    ("1500", "Equipment and vehicles", "المعدات ووسائل النقل", "fixed_asset", False, None),
    ("1590", "Accumulated depreciation", "مجمع الإهلاك", "fixed_asset", False, None),
    ("2100", "Trade payables", "الموردون", "payable", True, "payable"),
    ("2110", "Other payables", "دائنون آخرون", "payable", True, None),
    ("2150", "Goods received not billed", "بضاعة مستلمة لم تصل فواتيرها",
     "current_liability", True, "stock_input"),
    ("2200", "Output VAT", "ضريبة القيمة المضافة على المبيعات", "current_liability", False,
     "output_vat"),
    ("2210", "Withholding tax payable", "ضريبة الخصم والإضافة", "current_liability", False,
     None),
    ("2300", "Customer advances", "دفعات مقدمة من العملاء", "current_liability", False, None),
    ("2400", "Accrued expenses", "مصروفات مستحقة", "current_liability", False, None),
    ("2600", "Long-term loans", "قروض طويلة الأجل", "long_liability", False, None),
    ("3100", "Share capital", "رأس المال", "equity", False, None),
    ("3200", "Retained earnings", "الأرباح المرحلة", "equity", False, "earnings"),
    ("3900", "Current year earnings", "أرباح العام", "earnings", False, None),
    ("4100", "Sales of goods", "مبيعات البضائع", "income", False, "income"),
    ("4110", "Sales returns", "مردودات المبيعات", "income", False, None),
    ("4200", "Services revenue", "إيرادات الخدمات", "income", False, None),
    ("5100", "Cost of goods sold", "تكلفة البضاعة المباعة", "cost_of_sales", False, "cogs"),
    ("5110", "Purchase price differences", "فروق أسعار الشراء", "cost_of_sales", False,
     "price_difference"),
    ("5120", "Stock count differences", "فروق الجرد", "cost_of_sales", False,
     "inventory_loss"),
    ("5130", "Expired and damaged stock written off", "إعدام مخزون منتهي أو تالف",
     "cost_of_sales", False, "scrap"),
    ("6100", "Salaries and wages", "الرواتب والأجور", "expense", False, None),
    ("6200", "Rent", "الإيجار", "expense", False, None),
    ("6300", "Cold-chain storage and transport", "تخزين ونقل مبرد", "expense", False, None),
    ("6400", "Registration and licence fees", "رسوم التسجيل والتراخيص", "expense", False,
     None),
    ("6500", "General expenses", "مصروفات عامة", "expense", False, "expense"),
    ("6600", "Bank charges", "مصروفات بنكية", "expense", False, None),
    ("6900", "Depreciation", "الإهلاك", "depreciation", False, None),
    ("7100", "Foreign exchange gains", "أرباح فروق العملة", "other_income", False,
     "exchange_gain"),
    ("7200", "Foreign exchange losses", "خسائر فروق العملة", "expense", False,
     "exchange_loss"),
    ("7300", "Cash discounts and rounding", "خصم نقدي وفروق تقريب", "expense", False,
     "discount"),
]

JOURNALS = [  # code, name, kind, default account code, role
    ("INV", "Customer invoices", "sale", None, "sale_journal"),
    ("BILL", "Vendor bills", "purchase", None, "purchase_journal"),
    ("STK", "Stock valuation", "general", None, "stock_journal"),
    ("MISC", "Miscellaneous", "general", None, "general_journal"),
    ("BNK1", "Bank", "bank", "1100", None),
    ("CSH1", "Cash", "cash", "1110", None),
]

TEMPLATES = {
    "eg": {
        "name": "Egypt (VAT)",
        "accounts": GENERIC_ACCOUNTS,
        "journals": JOURNALS,
        # name, scope, rate, account role, group, authority code, default?
        "taxes": [
            ("VAT 14% (sales)", "sale", Decimal("14"), "output_vat", "VAT", "T1", True),
            ("VAT 0% (sales, zero-rated)", "sale", Decimal("0"), None, "VAT", "T1", False),
            ("VAT exempt (sales)", "sale", Decimal("0"), None, "Exempt", "", False),
            ("VAT 14% (purchases)", "purchase", Decimal("14"), "input_vat", "VAT", "T1", True),
            ("VAT 0% (purchases)", "purchase", Decimal("0"), None, "VAT", "", False),
            ("VAT exempt (purchases)", "purchase", Decimal("0"), None, "Exempt", "", False),
        ],
        "payment_terms": [("Immediate payment", [(100, 0)]), ("30 days", [(100, 30)]),
                          ("60 days", [(100, 60)]), ("90 days", [(100, 90)]),
                          ("50% advance, 50% in 60 days", [(50, 0), (50, 60)])],
    },
    "generic": {
        "name": "Generic (no taxes)",
        "accounts": [a for a in GENERIC_ACCOUNTS if a[5] not in ("input_vat", "output_vat")],
        "journals": JOURNALS,
        "taxes": [],
        "payment_terms": [("Immediate payment", [(100, 0)]), ("30 days", [(100, 30)])],
    },
}
