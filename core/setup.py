"""Keep database tables in step with what apps declare in code."""


def sync_roles():
    from .models import Role
    from .registry import ROLES

    for code, info in ROLES.items():
        Role.objects.update_or_create(
            code=code, defaults={"name": info["name"], "description": info["description"],
                                 "order": info["order"]})


def sync_after_migrate(sender, **kwargs):
    from django.db import connection

    if "core_role" in connection.introspection.table_names():
        sync_roles()
