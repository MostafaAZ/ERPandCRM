"""Excel and PDF export of tables, stamped with the company, the filters, the
user and the time. Adapted from the Theis prototype's report exports.

    tables = [{"title": "Stock on hand", "headers": [...], "rows": [[...], ...]}]
    return excel_response("stock.xlsx", "Stock on hand", tables, request)
"""
import io
from datetime import date, datetime
from decimal import Decimal

from django.http import HttpResponse
from django.utils import timezone


def _stamp(title, request, filters_text=""):
    user = request.user
    lines = [title, f"{request.company}"]
    if filters_text:
        lines.append(f"Filters: {filters_text}")
    lines.append(f"Exported by {user.get_full_name() or user.email} on "
                 f"{timezone.localtime():%d %b %Y %H:%M}")
    return lines


def _cell(v):
    if isinstance(v, (int, float, Decimal, date, datetime)) or v is None:
        if isinstance(v, datetime) and timezone.is_aware(v):
            return timezone.localtime(v).replace(tzinfo=None)
        return v
    return str(v)


def to_excel(title, tables, request, filters_text="", kpis=()):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    first = True
    fill = PatternFill("solid", fgColor="DDE7F0")
    for t in tables or [{"title": title, "headers": [], "rows": []}]:
        ws = wb.active if first else wb.create_sheet()
        first = False
        ws.title = (t["title"][:31] or "Sheet").replace("/", "-")
        row = 1
        for i, line in enumerate(_stamp(t["title"], request, filters_text)):
            ws.cell(row=row, column=1, value=line).font = Font(bold=i == 0, size=13 if i == 0 else 10)
            row += 1
        if kpis and t is tables[0]:
            row += 1
            for label, value in kpis:
                ws.cell(row=row, column=1, value=label).font = Font(bold=True)
                ws.cell(row=row, column=2, value=_cell(value))
                row += 1
        row += 1
        for c, h in enumerate(t["headers"], start=1):
            cell = ws.cell(row=row, column=c, value=h)
            cell.font, cell.fill = Font(bold=True), fill
            ws.column_dimensions[cell.column_letter].width = max(12, min(45, len(str(h)) + 6))
        for data in t["rows"]:
            row += 1
            for c, v in enumerate(data, start=1):
                ws.cell(row=row, column=c, value=_cell(v))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_pdf(title, tables, request, filters_text="", kpis=(), paragraphs=(), landscape=True):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.pagesizes import landscape as land
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=land(A4) if landscape else A4, title=title,
                            leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm,
                            bottomMargin=12 * mm)
    styles = getSampleStyleSheet()
    stamp = _stamp(title, request, filters_text)
    story = [Paragraph(esc(stamp[0]), styles["Title"])]
    story += [Paragraph(esc(s), styles["Normal"]) for s in stamp[1:]]
    story.append(Spacer(1, 5 * mm))
    if kpis:
        kt = Table([[k, str(v)] for k, v in kpis], hAlign="LEFT")
        kt.setStyle(TableStyle([("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey)]))
        story += [kt, Spacer(1, 5 * mm)]
    for p in paragraphs:
        story += [Paragraph(esc(p), styles["BodyText"]), Spacer(1, 2 * mm)]
    cell = styles["BodyText"].clone("cell", fontSize=8, leading=10)
    for t in tables:
        if len(tables) > 1 or t["title"] != title:
            story.append(Paragraph(esc(t["title"]), styles["Heading3"]))
        if not t["rows"]:
            story.append(Paragraph("No data.", styles["Italic"]))
            continue
        data = [[Paragraph(f"<b>{esc(h)}</b>", cell) for h in t["headers"]]]
        data += [[Paragraph(esc(fmt(v)), cell) for v in r] for r in t["rows"]]
        tb = Table(data, repeatRows=1, hAlign="LEFT")
        tb.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DDE7F0")),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                                ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [tb, Spacer(1, 4 * mm)]
    doc.build(story)
    return buf.getvalue()


def esc(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, Decimal):
        return f"{v:,.2f}"
    if isinstance(v, datetime):
        return f"{timezone.localtime(v) if timezone.is_aware(v) else v:%d %b %Y %H:%M}"
    if isinstance(v, date):
        return f"{v:%d %b %Y}"
    return str(v)


def excel_response(filename, title, tables, request, filters_text="", kpis=()):
    resp = HttpResponse(to_excel(title, tables, request, filters_text, kpis),
                        content_type="application/vnd.openxmlformats-officedocument."
                                     "spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


def pdf_response(filename, title, tables, request, filters_text="", kpis=(), paragraphs=(),
                 landscape=True, inline=False):
    resp = HttpResponse(to_pdf(title, tables, request, filters_text, kpis, paragraphs,
                               landscape), content_type="application/pdf")
    disp = "inline" if inline else "attachment"
    resp["Content-Disposition"] = f'{disp}; filename="{filename}"'
    return resp
