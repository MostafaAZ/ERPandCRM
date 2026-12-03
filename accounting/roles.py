"""Who may see and do what in accounting (role codes from core.hooks)."""
VIEW = ("admin", "management", "gm", "finance", "accountant")
POST = ("finance", "accountant")                 # validate documents, record payments
DRAFT = POST + ("procurement", "sales_manager")  # prepare draft bills and invoices
CONFIG = ("admin", "finance")
LOCK = ("finance",)
