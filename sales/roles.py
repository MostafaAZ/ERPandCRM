"""Who may see and do what in sales (role codes from core.hooks)."""
VIEW = ("admin", "management", "gm", "finance", "accountant", "sales_manager", "sales",
        "warehouse", "inventory", "regulatory")
EDIT = ("sales", "sales_manager")
INVOICE = ("finance", "accountant", "sales_manager")
APPROVE = ("sales_manager", "gm", "finance")
PRICES = ("sales_manager", "admin")
TERMS = ("sales_manager", "finance", "admin")
ANALYSIS = ("admin", "management", "gm", "finance", "sales_manager")
# Sales representatives see only their own customers' orders.
OWN_ONLY = ("sales",)
