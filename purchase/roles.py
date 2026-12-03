"""Who may see and do what in purchase (role codes from core.hooks)."""
VIEW = ("admin", "management", "gm", "finance", "accountant", "procurement", "inventory",
        "warehouse", "regulatory")
EDIT = ("procurement",)
APPROVE = ("gm", "management")
BILL = ("procurement", "accountant", "finance")
PRICES = ("procurement", "admin")
ANALYSIS = ("admin", "management", "gm", "finance", "procurement")
