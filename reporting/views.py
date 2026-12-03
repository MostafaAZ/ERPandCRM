"""Management dashboards: executive briefing, stock health, write-offs."""
import json

from django.contrib import messages
from django.shortcuts import render
from django.utils import translation

from core.access import role_required
from core.exports import excel_response, pdf_response
from core.services import audit

from . import ai
from . import roles as R
from . import services as S
from . import story as ST


def _days(request, default):
    raw = request.GET.get("days") or request.POST.get("days") or ""
    allowed = [d for d, _ in S.PERIODS]
    return int(raw) if raw.isdigit() and int(raw) in allowed else default


def _render(request, key, default_days):
    days = _days(request, default_days)
    data = S.DASHBOARDS[key](request.company, days)
    cur = data["currency"]
    persp = request.GET.get("p") or request.POST.get("p") or ST.default_perspective(
        request.user)
    if persp not in dict(ST.PERSPECTIVES):
        persp = "ceo"
    analysis = ST.summarise(data, persp)
    can_ai = request.user.has_role(*R.AI) and ai.available()
    if request.method == "POST" and request.POST.get("action") == "ai" and can_ai:
        try:
            analysis = ai.analyse(data, request.company, persp,
                                  translation.get_language() or "en")
            audit(request.user, "ai", f"AI analysis of {data['title']} ({persp})",
                  key, company=request.company)
        except ai.AIUnavailable as e:
            messages.warning(request, str(e))
    start, end = data["period"]
    ftext = f"{start:%d %b %Y} to {end:%d %b %Y}"
    kpi_rows = [(k.label, k.display(cur)) for k in data["kpis"]]
    fmt = request.GET.get("export")
    if fmt == "xlsx":
        tables = data["tables"] + [{"title": "Analysis", "headers": ["Analysis"],
                                    "rows": [[p] for p in ST.as_paragraphs(analysis)]}]
        return excel_response(f"{key}.xlsx", data["title"], tables, request, ftext, kpi_rows)
    if fmt == "pdf":
        return pdf_response(f"{key}.pdf", data["title"], data["tables"], request, ftext,
                            kpi_rows, paragraphs=ST.as_paragraphs(analysis))
    return render(request, "reporting/dashboard.html", {
        "data": data, "kpis": [(k, k.display(cur)) for k in data["kpis"]],
        "charts_json": json.dumps(data["charts"]), "analysis": analysis, "periods": S.PERIODS,
        "days": days, "perspectives": ST.PERSPECTIVES, "perspective": persp, "can_ai": can_ai,
        "ai_role": request.user.has_role(*R.AI), "period_text": ftext})


@role_required(*R.EXECUTIVE)
def executive(request):
    return _render(request, "executive", 90)


@role_required(*R.STOCK)
def stock(request):
    return _render(request, "stock", 90)


@role_required(*R.WRITE_OFFS)
def writeoffs(request):
    return _render(request, "writeoffs", 365)
