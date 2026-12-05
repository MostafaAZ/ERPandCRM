from django.conf import settings
from django.urls import NoReverseMatch, reverse

from .registry import NAV, NAV_GROUPS


def _matches(item, path):
    """Length of the item's URL when it matches ``path``, else -1."""
    url = item["url"]
    if path == url:
        return len(url) + 1          # its own page beats any prefix match
    if item["exact"] or url == "/":
        return -1
    return len(url) if path.startswith(url) else -1


def build_nav(request):
    """Menu modules and pages the user's roles allow, with badges.

    Each module carries its pages in ``items`` (flat, menu order) and in
    ``groups`` (daily work, then reports, then configuration). Only the page
    with the longest matching URL is active, so a module's start page is not
    lit up next to the page actually open."""
    sections = []
    show = getattr(settings, "NAV_SECTIONS", [])
    hide = getattr(settings, "NAV_HIDE", [])
    rank = {g: n for n, (g, _) in enumerate(NAV_GROUPS)}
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
            badge = 0
            if i.badge is not None:
                try:
                    badge = i.badge(request)
                except Exception:  # a badge must never break the page
                    badge = 0
            items.append({"label": i.label, "url": url, "active": False, "badge": badge,
                          "group": i.group if i.group in rank else "", "exact": i.exact,
                          "url_name": i.url_name})
        if not items:
            continue
        ordered = sorted(items, key=lambda x: rank[x["group"]])  # stable: keeps item order
        groups = [{"key": g, "title": t, "items": [x for x in ordered if x["group"] == g]}
                  for g, t in NAV_GROUPS]
        sections.append({"key": s.key, "title": s.title, "icon": s.icon, "items": items,
                         "groups": [g for g in groups if g["items"]],
                         "url": ordered[0]["url"], "open": False, "active": False,
                         "badge": sum(x["badge"] or 0 for x in items)})
    best, best_len = None, -1
    for s in sections:
        for i in s["items"]:
            n = _matches(i, request.path)
            if n > best_len:
                best, best_len = (s, i), n
    if best:
        best[0]["open"] = best[0]["active"] = True
        best[1]["active"] = True
    for s in sections:
        for g in s["groups"]:
            g["open"] = any(i["active"] for i in g["items"])
    return sections


def active_nav(sections):
    """(module, page) of the open page, or (None, None)."""
    for s in sections:
        if s["active"]:
            return s, next(i for i in s["items"] if i["active"])
    return None, None


def auto_breadcrumbs(request, module, page):
    """Module > page. The page itself is left out when it is the one open,
    because its title is the heading below the trail."""
    if module is None or module["key"] == "home":
        return []
    crumbs = [(module["title"], module["url"])]
    if request.path != page["url"] and page["url"] != module["url"]:
        crumbs.append((page["label"], page["url"]))
    return crumbs


def app_context(request):
    from django.utils import translation

    lang = translation.get_language() or "en"
    ctx = {"PRODUCT_NAME": settings.PRODUCT_NAME, "PRODUCT_TAGLINE": settings.PRODUCT_TAGLINE,
           "LANG": lang,
           "DIR": "rtl" if lang.startswith("ar") else "ltr"}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and getattr(request, "company", None):
        sections = build_nav(request)
        module, page = active_nav(sections)
        ctx["nav_sections"] = sections
        ctx["nav_modules"] = [s for s in sections if s["key"] != "home"]
        ctx["nav_home"] = next((s for s in sections if s["key"] == "home"), None)
        ctx["nav_module"] = module if module and module["key"] != "home" else None
        ctx["nav_page"] = page
        ctx["breadcrumbs"] = auto_breadcrumbs(request, module, page)
        ctx["company"] = request.company
        ctx["user_companies"] = user.allowed_companies()
        ctx["unread_notifications"] = user.notifications.filter(is_read=False).count()
        ctx["recent_notifications"] = user.notifications.all()[:6]
        ctx["initials"] = "".join(p[0] for p in str(user).split()[:2] if p).upper() or "U"
    return ctx
