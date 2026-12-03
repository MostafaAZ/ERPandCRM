"""Who may see the management reports (role codes from core.hooks)."""
EXECUTIVE = ("admin", "management", "gm", "finance")
STOCK = ("admin", "management", "gm", "finance", "inventory", "procurement", "sales_manager",
         "qa")
WRITE_OFFS = ("admin", "management", "gm", "finance", "inventory", "qa")
AI = ("management", "gm", "finance")
