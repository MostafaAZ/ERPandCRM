"""Read configurable business rules.

Rules are declared with ``registry.register_rule`` and stored per company in
``BusinessRule``. A company that never changed a rule gets its default.
"""
from decimal import Decimal

from .registry import RULES


def rule(key, company=None):
    """Current value of a business rule as a Decimal."""
    spec = RULES.get(key)
    if spec is None:
        raise KeyError(f"Unknown business rule {key!r}: register it with register_rule().")
    if company is not None:
        from .models import BusinessRule

        value = (BusinessRule.objects.filter(company=company, key=key)
                 .values_list("value", flat=True).first())
        if value is not None:
            return Decimal(value)
    return spec.default


def rule_int(key, company=None):
    return int(rule(key, company))


def set_rule(company, key, value, user=None):
    from django.core.exceptions import ValidationError
    from django.utils import timezone

    from .models import BusinessRule

    spec = RULES[key]
    value = Decimal(str(value))
    if spec.min_value is not None and value < spec.min_value or \
            spec.max_value is not None and value > spec.max_value:
        raise ValidationError(
            f"{spec.name} must be between {spec.min_value} and {spec.max_value}.")
    obj, _ = BusinessRule.objects.update_or_create(
        company=company, key=key,
        defaults={"value": value, "changed_by": user, "changed_at": timezone.now()})
    return obj
