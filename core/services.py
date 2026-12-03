"""Cross-cutting services: audit trail, notifications, currency conversion."""
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail

from .models import AuditLog, ExchangeRate, Notification, User


def audit(user, action, description, record_ref="", old="", new="", request=None,
          company=None):
    """Write an append-only audit entry."""
    ip = request.META.get("REMOTE_ADDR") if request is not None else None
    if company is None and request is not None:
        company = getattr(request, "company", None)
    return AuditLog.objects.create(
        company=company,
        user=user if (user is not None and user.is_authenticated) else None,
        action=action,
        description=str(description)[:255],
        record_ref=str(record_ref)[:80],
        old_value="" if old is None else str(old),
        new_value="" if new is None else str(new),
        ip_address=ip,
    )


def users_with_role(*codes, company=None):
    qs = User.objects.filter(is_active=True)
    if company is not None:
        qs = qs.filter(companies=company)
    return list(qs.filter(roles__code__in=codes).distinct())


def notify(users, message, link="", level="info", email=True):
    """Create in-app notifications and send an email copy."""
    if isinstance(users, User):
        users = [users]
    users = [u for u in users if u is not None]
    for u in users:
        Notification.objects.create(user=u, message=message[:255], link=link, level=level)
    if email and users:
        body = message + (f"\n\nOpen: {settings.BASE_URL}{link}" if link else "")
        send_mail(f"{settings.PRODUCT_NAME}: {message[:80]}", body, None,
                  [u.email for u in users], fail_silently=True)


def notify_roles(codes, message, link="", level="info", email=True, company=None):
    if isinstance(codes, str):
        codes = [codes]
    notify(users_with_role(*codes, company=company), message, link, level, email)


def exchange_rate(company, currency, on_date=None):
    """Value of one unit of ``currency`` in the company currency on a date
    (latest rate on or before it)."""
    if currency == company.currency or currency.pk == company.currency_id:
        return Decimal(1)
    qs = ExchangeRate.objects.filter(company=company, currency=currency)
    if on_date is not None:
        qs = qs.filter(date__lte=on_date)
    rate = qs.order_by("-date").values_list("rate", flat=True).first()
    if rate is None:
        raise LookupError(f"No exchange rate for {currency} in {company}.")
    return Decimal(rate)


def convert(amount, from_currency, to_currency, company, on_date=None, round_result=True):
    """Convert an amount between currencies through the company currency."""
    amount = Decimal(amount)
    if from_currency.pk == to_currency.pk:
        result = amount
    else:
        in_company = amount * exchange_rate(company, from_currency, on_date)
        result = in_company / exchange_rate(company, to_currency, on_date)
    return to_currency.round(result) if round_result else result
