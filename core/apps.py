from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Core"

    def ready(self):
        from django.db.models.signals import post_migrate

        from . import hooks  # noqa: F401
        from .setup import sync_after_migrate

        post_migrate.connect(sync_after_migrate, sender=self)
