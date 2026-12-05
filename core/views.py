import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone, translation
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import registry
from .access import role_required
from .crud import Crud
from .forms import (CodeForm, CompanyForm, ExchangeRateForm, LoginForm, ProfileForm, RuleForm,
                    UserForm, model_form_for)
from .models import (AuditLog, Company, Country, Currency, ExchangeRate, LoginCode,
                     Notification, ReasonCode, Region, RegulatoryAuthority, Reminder, Species,
                     Uom, UomCategory, User)
from .reminders import for_user
from .rules import rule, rule_int, set_rule
from .services import audit, notify_roles


def _safe_next(request, nxt, default="/"):
    if nxt and url_has_allowed_host_and_scheme(nxt, {request.get_host()}):
        return nxt
    return default


# ---------------------------------------------------------------------------
# Log in, two-factor code, log out
# ---------------------------------------------------------------------------
def _register_failure(user):
    user.failed_login_attempts += 1
    if user.failed_login_attempts >= rule_int("max_failed_logins", user.default_company) \
            and not user.is_locked:
        user.is_locked = True
        notify_roles("admin", f"Account {user.email} locked after "
                              f"{user.failed_login_attempts} failed login attempts.",
                     f"/settings/users/{user.pk}/", level="danger")
    user.save(update_fields=["failed_login_attempts", "is_locked"])


def _send_code(request, user):
    code = f"{secrets.randbelow(1_000_000):06d}"
    LoginCode.objects.filter(user=user, used=False).update(used=True)
    LoginCode.objects.create(user=user, code=code)
    send_mail(f"{settings.PRODUCT_NAME} login code",
              f"Your one-time login code is {code}. It is valid for 10 minutes.",
              None, [user.email], fail_silently=True)
    if settings.SHOW_DEV_OTP:
        messages.info(request, f"Development mode: your one-time code is {code}.")


def _complete_login(request, user):
    user.failed_login_attempts = 0
    user.save(update_fields=["failed_login_attempts"])
    login(request, user, backend="core.auth.EmailBackend")
    translation.activate(user.language)
    request.session["_language"] = user.language
    audit(user, "login", "Logged in", f"USER-{user.pk}", request=request,
          company=user.default_company)
    nxt = request.session.pop("pending_next", "")
    request.session.pop("pending_user", None)
    response = redirect(_safe_next(request, nxt))
    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, user.language)
    return response


def login_view(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].lower()
        password = form.cleaned_data["password"]
        user = User.objects.filter(email__iexact=email).first()
        if user and user.is_locked:
            messages.error(request, "This account is locked. The System Administrator has "
                                    "been notified.")
        elif user and not user.is_active and user.check_password(password):
            messages.error(request, "This account has been deactivated.")
        else:
            auth_user = authenticate(request, email=email, password=password)
            if auth_user is None:
                if user:
                    _register_failure(user)
                messages.error(request, "Invalid email address or password.")
            else:
                request.session["pending_next"] = request.GET.get("next", "")
                if not settings.REQUIRE_2FA:
                    return _complete_login(request, auth_user)
                request.session["pending_user"] = auth_user.pk
                _send_code(request, auth_user)
                return redirect("core:login_verify")
    return render(request, "core/login.html", {"form": form})


def login_verify(request):
    uid = request.session.get("pending_user")
    if not uid:
        return redirect("core:login")
    user = get_object_or_404(User, pk=uid, is_active=True)
    form = CodeForm(request.POST or None)
    if request.method == "POST" and "resend" in request.POST:
        _send_code(request, user)
        messages.success(request, "A new code has been sent.")
        return redirect("core:login_verify")
    if request.method == "POST" and form.is_valid():
        code = LoginCode.objects.filter(user=user, used=False).order_by("-created_at").first()
        if code and code.is_valid() and secrets.compare_digest(code.code,
                                                               form.cleaned_data["code"]):
            code.used = True
            code.save(update_fields=["used"])
            return _complete_login(request, user)
        messages.error(request, "The code is incorrect or has expired. You can request a "
                                "new one.")
    return render(request, "core/login_verify.html", {"form": form, "pending": user})


def logout_view(request):
    if request.method == "POST":
        logout(request)
        messages.info(request, "You have been logged out.")
    return redirect("core:login")


@require_POST
def set_language(request):
    code = request.POST.get("language", "en")
    if code not in dict(settings.LANGUAGES):
        code = "en"
    nxt = _safe_next(request, request.POST.get("next"))
    translation.activate(code)
    response = redirect(nxt)
    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, code, max_age=365 * 24 * 3600,
                        samesite="Lax")
    if request.user.is_authenticated:
        request.user.language = code
        request.user.save(update_fields=["language"])
    return response


@role_required()
@require_POST
def switch_company(request):
    company = get_object_or_404(request.user.allowed_companies(), pk=request.POST.get("company"))
    request.session["company_id"] = company.pk
    messages.success(request, f"You are now working in {company}.")
    return redirect(_safe_next(request, request.POST.get("next")))


# ---------------------------------------------------------------------------
# Dashboard, reminders, notifications, search, profile
# ---------------------------------------------------------------------------
@role_required()
def dashboard(request):
    from .context_processors import build_nav
    from .recent import recent_for

    hour = timezone.localtime().hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    tasks = []
    for fn in registry.TASKS:
        tasks.extend(t for t in (fn(request) or []) if t.count)
    modules = [dict(s, tasks=0) for s in build_nav(request) if s["key"] != "home"]
    for t in tasks:   # count each task under the module whose page its link opens
        best, best_len = None, 0
        for m in modules:
            for i in m["items"]:
                if t.url.startswith(i["url"]) and len(i["url"]) > best_len:
                    best, best_len = m, len(i["url"])
        if best:
            best["tasks"] += t.count
    for m in modules:  # the menu badges count waiting work too; show the larger
        m["tasks"] = max(m["tasks"], m["badge"])
    reminders = for_user(request.user, request.company)
    return render(request, "core/dashboard.html", {
        "greeting": greeting, "tasks": tasks, "reminders": reminders[:3],
        "reminder_count": len(reminders), "modules": modules,
        "recent": recent_for(request, 6),
        "alerts": request.user.notifications.filter(is_read=False)[:6]})


@role_required()
def palette(request):
    """Command palette: menu pages the user may open, records from every
    app's search hook, and the recently viewed records (JSON)."""
    from django.http import JsonResponse
    from django.utils.translation import gettext

    from .context_processors import build_nav
    from .recent import recent_for

    q = request.GET.get("q", "").strip()
    words = q.lower().split()
    pages = []
    for s in build_nav(request):
        module = gettext(s["title"])
        for i in s["items"]:
            label = gettext(i["label"])
            hay = f"{module} {label} {s['title']} {i['label']}".lower()
            if words and all(w in hay for w in words):
                pages.append({"label": label, "module": module, "url": i["url"],
                              "icon": s["icon"]})
    records = []
    if len(q) >= 2:
        for fn in registry.SEARCH:
            for r in (fn(request, q) or [])[:5]:
                records.append({"group": gettext(r.group), "label": str(r.label),
                                "url": r.url, "detail": gettext(str(r.detail or ""))})
    recent = [{"label": r.label, "module": gettext(r.module) if r.module else "",
               "url": r.url, "icon": r.icon or "bi-clock-history"}
              for r in recent_for(request) if not words or
              all(w in f"{r.label} {r.module}".lower() for w in words)]
    return JsonResponse({"q": q, "pages": pages[:12], "records": records[:25],
                         "recent": recent})


@role_required()
def reminders(request):
    show = request.GET.get("show", "open")
    statuses = {"open": [Reminder.OPEN], "snoozed": [Reminder.SNOOZED],
                "done": [Reminder.DONE, Reminder.RESOLVED]}.get(show, [Reminder.OPEN])
    items = for_user(request.user, request.company, statuses)
    return render(request, "core/reminders.html", {"items": items, "show": show})


@role_required()
@require_POST
def reminder_action(request, pk):
    r = get_object_or_404(Reminder, pk=pk, company=request.company)
    if not r.visible_to(request.user):
        return redirect("core:reminders")
    if request.POST.get("action") == "snooze":
        days = rule_int("reminder_snooze_days", request.company)
        r.status, r.snoozed_until = Reminder.SNOOZED, timezone.localdate() + timedelta(days)
        messages.info(request, f"Hidden for {days} days.")
    else:
        r.status, r.done_at, r.done_by = Reminder.DONE, timezone.now(), request.user
        messages.success(request, "Marked as done.")
    r.save()
    audit(request.user, "reminder", f"Reminder {r.get_status_display().lower()}: {r.title}",
          f"REM-{r.pk}", request=request)
    return redirect("core:reminders")


@role_required()
def notifications(request):
    if request.method == "POST":
        request.user.notifications.filter(is_read=False).update(is_read=True)
        return redirect("core:notifications")
    return render(request, "core/notifications.html",
                  {"items": request.user.notifications.all()[:100]})


@role_required()
def open_notification(request, pk):
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    n.is_read = True
    n.save(update_fields=["is_read"])
    return redirect(_safe_next(request, n.link, "/notifications/"))


@role_required()
def search(request):
    q = request.GET.get("q", "").strip()
    groups = {}
    if len(q) >= 2:
        for fn in registry.SEARCH:
            for r in fn(request, q) or []:
                groups.setdefault(r.group, []).append(r)
    return render(request, "core/search.html", {"q": q, "groups": groups})


@role_required()
def profile(request):
    form = ProfileForm(request.POST if "profile" in request.POST else None,
                       instance=request.user)
    pw = PasswordChangeForm(request.user, request.POST if "password" in request.POST else None)
    for f in pw.fields.values():
        f.widget.attrs["class"] = "form-control"
    if request.method == "POST":
        if "profile" in request.POST and form.is_valid():
            form.save()
            messages.success(request, "Profile saved.")
            return redirect("core:profile")
        if "password" in request.POST and pw.is_valid():
            pw.save()
            update_session_auth_hash(request, pw.user)
            audit(request.user, "update", "Changed own password", f"USER-{request.user.pk}",
                  request=request)
            messages.success(request, "Password changed.")
            return redirect("core:profile")
    return render(request, "core/profile.html", {"form": form, "pw": pw})


# ---------------------------------------------------------------------------
# Settings: users, companies, rules, reference data, rates, audit trail
# ---------------------------------------------------------------------------
@role_required("admin")
def users(request):
    qs = User.objects.prefetch_related("roles", "companies")
    if not request.user.is_superuser:
        qs = qs.filter(companies=request.company)
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(email__icontains=q) | Q(first_name__icontains=q) |
                       Q(last_name__icontains=q))
    return render(request, "core/users.html", {"items": qs.distinct(), "q": q})


@role_required("admin")
def user_edit(request, pk=None):
    obj = get_object_or_404(User, pk=pk) if pk else None
    form = UserForm(request.POST or None, instance=obj)
    if not request.user.is_superuser:
        form.fields["companies"].queryset = request.user.allowed_companies()
    if request.method == "POST" and form.is_valid():
        old_roles = sorted(obj.role_codes()) if obj else []
        user = form.save()
        audit(request.user, "create" if obj is None else "update",
              f"{'Created' if obj is None else 'Updated'} user {user.email}",
              f"USER-{user.pk}", old=",".join(old_roles),
              new=",".join(sorted(user.roles.values_list("code", flat=True))), request=request)
        messages.success(request, "User saved.")
        return redirect("core:users")
    return render(request, "core/form.html", {
        "title": f"Edit user: {obj}" if obj else "New user", "form": form,
        "back": "/settings/users/"})


company_crud = Crud(Company, CompanyForm, columns=[
    ("Name", "name"), ("Country", "country"), ("Currency", "currency"),
    ("Tax ID", "tax_id"), ("Active", "is_active")],
    search=["name", "legal_name"], base="/settings/companies/")


@role_required("admin", "management")
def rules(request):
    rows = []
    for key, spec in sorted(registry.RULES.items(), key=lambda kv: (kv[1].module, kv[1].name)):
        rows.append({"spec": spec, "value": rule(key, request.company),
                     "is_default": rule(key, request.company) == spec.default})
    return render(request, "core/rules.html", {"rows": rows})


@role_required("admin", "management")
def rule_edit(request, key):
    spec = registry.RULES.get(key)
    if spec is None:
        return redirect("core:rules")
    old = rule(key, request.company)
    form = RuleForm(request.POST or None, initial={"value": old})
    if request.method == "POST" and form.is_valid():
        try:
            set_rule(request.company, key, form.cleaned_data["value"], request.user)
        except ValidationError as e:
            form.add_error("value", e.messages[0])
        else:
            audit(request.user, "configuration", f"Changed rule {spec.name}", key,
                  old=old, new=form.cleaned_data["value"], request=request)
            messages.success(request, f"{spec.name} updated.")
            return redirect("core:rules")
    return render(request, "core/form.html", {
        "title": f"{spec.name} ({spec.unit})", "form": form, "back": "/settings/rules/",
        "intro": spec.description})


# Reference data: one Crud per model, listed on one hub page.
REFERENCE = {
    "currencies": Crud(Currency, model_form_for(Currency, ["code", "name", "symbol",
                                                           "decimal_places", "is_active"]),
                       columns=[("Code", "code"), ("Name", "name"), ("Symbol", "symbol")],
                       search=["code", "name"]),
    "countries": Crud(Country, model_form_for(Country, ["code", "name", "name_ar", "currency",
                                                       "is_active"]),
                      columns=[("Code", "code"), ("Name", "name"), ("Currency", "currency")],
                      search=["code", "name"]),
    "regions": Crud(Region, model_form_for(Region, ["country", "name", "name_ar", "aliases",
                                                    "is_active"]),
                    columns=[("Name", "name"), ("Country", "country"), ("Active", "is_active")],
                    search=["name", "aliases"]),
    "uom-categories": Crud(UomCategory, model_form_for(UomCategory, ["name"]),
                           columns=[("Name", "name")], search=["name"]),
    "units": Crud(Uom, model_form_for(Uom, ["category", "name", "uom_type", "ratio",
                                            "rounding", "is_active"]),
                  columns=[("Name", "name"), ("Category", "category"), ("Type", "uom_type"),
                           ("Ratio", "ratio")], search=["name"]),
    "species": Crud(Species, model_form_for(Species, ["name", "name_ar", "group",
                                                      "is_food_producing", "is_active"]),
                    columns=[("Name", "name"), ("Group", "group"),
                             ("Food-producing", "is_food_producing")], search=["name"]),
    "authorities": Crud(RegulatoryAuthority, model_form_for(
        RegulatoryAuthority, ["country", "code", "name", "is_active"]),
        columns=[("Code", "code"), ("Name", "name"), ("Country", "country")],
        search=["code", "name"]),
    "reason-codes": Crud(ReasonCode, model_form_for(ReasonCode, ["kind", "code", "label",
                                                                 "label_ar", "is_active"]),
                         columns=[("Kind", "kind"), ("Code", "code"), ("Label", "label")],
                         search=["kind", "code", "label"]),
}
for _key, _crud in REFERENCE.items():
    _crud.base = f"/settings/reference/{_key}/"


@role_required("admin")
def reference(request):
    return render(request, "core/reference.html", {
        "items": [(k, c.title, c.model.objects.count()) for k, c in REFERENCE.items()]})


@role_required("admin", "finance", "accountant")
def rates(request):
    form = ExchangeRateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        rate, created = ExchangeRate.objects.update_or_create(
            company=request.company, currency=form.cleaned_data["currency"],
            date=form.cleaned_data["date"], defaults={"rate": form.cleaned_data["rate"]})
        audit(request.user, "configuration", f"Exchange rate {rate}", f"RATE-{rate.pk}",
              request=request)
        messages.success(request, "Exchange rate saved.")
        return redirect("core:rates")
    items = ExchangeRate.objects.filter(company=request.company).select_related("currency")
    return render(request, "core/rates.html", {"form": form, "items": items[:200]})


@role_required("admin", "management")
def audit_trail(request):
    qs = AuditLog.objects.select_related("user")
    if not request.user.is_superuser:
        qs = qs.filter(Q(company=request.company) | Q(company__isnull=True))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(description__icontains=q) | Q(record_ref__icontains=q) |
                       Q(user__email__icontains=q) | Q(action__icontains=q))
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    return render(request, "core/audit.html", {"page_obj": page, "q": q})
