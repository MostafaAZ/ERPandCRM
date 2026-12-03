"""Who may see and do what in inventory (role codes from core.hooks)."""
ALL = ("admin", "management", "gm", "finance", "accountant", "sales_manager", "sales",
       "procurement", "warehouse", "inventory", "qa", "regulatory")
VIEW = ALL
OPERATE = ("admin", "warehouse", "inventory")          # create and validate transfers
QA = ("qa",)
COUNT = ("admin", "inventory", "warehouse", "gm")
COUNT_MANAGE = ("admin", "inventory")
APPROVE = ("gm", "qa")
SCRAP_REQUEST = ("inventory", "warehouse", "qa")
RECALL = ("qa", "regulatory", "inventory", "gm")
VALUATION = ("admin", "management", "gm", "finance", "accountant", "inventory")
LANDED = ("finance", "accountant", "procurement", "inventory")
OFFER = ("sales", "sales_manager", "inventory")
CONFIG = ("admin", "inventory")
