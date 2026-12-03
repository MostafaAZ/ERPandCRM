from django.conf import settings
from django.urls import NoReverseMatch, reverse

from .registry import NAV


def build_nav(request):
    """Menu sections and items the user's roles allow, with badges."""
    sections = []
    show = getattr(settings, "NAV_SECTIONS", [])
    hide = getattr(settings, "NAV_HIDE", [])
    for s in sorted(NAV.values(), key=lambda s: s.order):
        if (show and s.key not in show) or s.key in hide:
            continue
        items = []
        for i in s.items:
            if i.roles and not request.user.has_role(*i.roles):
                continue
            try:
                url = reverse(i.url_name)
            except NoReverseMatch:
                continue
            active = request.path == url or (url != "/" and request.path.startswith(url))
            badge = 0
            if i.badge is not None:
                try:
                    badge = i.badge(request)
                except Exception:  # a badge must never break the page
                    badge = 0
            items.append({"label": i.label, "url": url, "active": active, "badge": badge})
        if items:
            sections.append({"key": s.key, "title": s.title, "icon": s.icon, "items": items,
                             "open": any(i["active"] for i in items)})
    return sections


def app_context(request):
    from django.utils import translation

    lang = translation.get_language() or "en"
    ctx = {"PRODUCT_NAME": settings.PRODUCT_NAME, "PRODUCT_TAGLINE": settings.PRODUCT_TAGLINE,
           "LANG": lang,
           "DIR": "rtl" if lang.startswith("ar") else "ltr"}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and getattr(request, "company", None):
        ctx["nav_sections"] = build_nav(request)
        ctx["company"] = request.company
        ctx["user_companies"] = user.allowed_companies()
        ctx["unread_notifications"] = user.notifications.filter(is_read=False).count()
        ctx["recent_notifications"] = user.notifications.all()[:6]
        ctx["initials"] = "".join(p[0] for p in str(user).split()[:2] if p).upper() or "U"
    return ctx
