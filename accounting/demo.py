"""Demo accounting setup: the Egyptian chart, VAT and journals."""
from .services import install_chart, settings_for


def seed(company, stdout):
    if settings_for(company) is None:
        install_chart(company, "eg")
        stdout.write("Accounting: Egyptian chart of accounts and VAT installed.")
