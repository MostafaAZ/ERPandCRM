"""Recently viewed records (the last ten per user and company).

Record pages are remembered automatically: a successful GET of a page whose
path ends in a number (``/sales/orders/12/``) under a menu page is stored
with the page's ``<title>``. A view can also remember a page itself:

    from core.recent import remember
    remember(request, f"{order} – {order.customer}", order.get_absolute_url())
"""
import html
import re

from django.utils import timezone

RECORD_PATH = re.compile(r"/\d+/$")
TITLE = re.compile(rb"<title>(.*?)</title>", re.S | re.I)


def remember(request, label, url=None, module="", icon=""):
    from .models import RecentItem

    user, company = getattr(request, "user", None), getattr(request, "company", None)
    if not (user and user.is_authenticated and company and label):
        return
    url = url or request.path
    RecentItem.objects.update_or_create(
        company=company, user=user, url=url[:255],
        defaults={"label": str(label)[:160], "module": str(module)[:60], "icon": icon[:40],
                  "viewed_at": timezone.now()})
    stale = RecentItem.objects.filter(company=company, user=user).values_list(
        "pk", flat=True)[RecentItem.KEEP:]
    if stale:
        RecentItem.objects.filter(pk__in=list(stale)).delete()


def recent_for(request, limit=None):
    from .models import RecentItem

    qs = RecentItem.objects.for_company(request.company).filter(user=request.user)
    return list(qs[:limit or RecentItem.KEEP])


def page_title(content):
    """The page's own title, without the product name after the dot."""
    m = TITLE.search(content[:4096])
    if not m:
        return ""
    text = html.unescape(m.group(1).decode("utf-8", "replace")).strip()
    return " ".join(text.rsplit(" · ", 1)[0].split())


def record_view(request, response):
    """Called by the company middleware after each response."""
    if (request.method != "GET" or response.status_code != 200
            or not RECORD_PATH.search(request.path) or "export" in request.GET
            or not response.get("Content-Type", "").startswith("text/html")
            or getattr(response, "streaming", False)):
        return
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and getattr(request, "company", None)):
        return
    from .context_processors import active_nav, build_nav

    module, page = active_nav(build_nav(request))
    if module is None or request.path == page["url"]:
        return
    label = page_title(response.content)
    if label:
        remember(request, label, request.path, module["title"], module["icon"])
