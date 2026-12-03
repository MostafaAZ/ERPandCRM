from django.apps import AppConfig


class PurchaseConfig(AppConfig):
    name = "purchase"
    verbose_name = "Purchase"

    def ready(self):
        from . import hooks  # noqa: F401
