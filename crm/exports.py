"""PDF and Excel exports of CRM reports, stamped with the filters, the user
and the time (the Theis export pattern, UC-28)."""
import io

from django.utils import timezone


def _stamp(title, filters_text, user, company):
    return [title, f"{company} · Filters: {filters_text or 'none'}",
            f"Exported by {user.get_full_name() or user.email} on "
            f"{timezone.localtime():%d %b %Y %H:%M}"]


def to_excel(title, filters_text, user, company, kpis, tables, analysis=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    for i, line in enumerate(_stamp(title, filters_text, user, company), start=1):
        ws.cell(row=i, column=1, value=line).font = Font(bold=i == 1, size=14 if i == 1 else 10)
    row = 5
    for label, value in kpis:
        ws.cell(row=row, column=1, value=label).font = Font(bold=True)
        ws.cell(row=row, column=2, value=str(value))
        row += 1
    for a in analysis or []:
        row += 1
        ws.cell(row=row, column=1, value=a["headline"]).font = Font(bold=True)
        for label, key in (("What the data shows", "explain"), ("Impact", "impact"),
                           ("Recommendation", "recommendation"), ("Based on", "basis")):
            row += 1
            ws.cell(row=row, column=1, value=label)
            ws.cell(row=row, column=2, value=a.get(key, ""))
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 60
    fill = PatternFill("solid", fgColor="E8EFFF")
    for n, t in enumerate(tables, start=1):
        sh = wb.create_sheet(f"{n}. {t['title']}"[:31].replace("/", "-"))
        sh.cell(row=1, column=1, value=t["title"]).font = Font(bold=True, size=12)
        for c, h in enumerate(t["headers"], start=1):
            cell = sh.cell(row=3, column=c, value=h)
            cell.font, cell.fill = Font(bold=True), fill
            sh.column_dimensions[cell.column_letter].width = max(14, len(str(h)) + 4)
        for r, data in enumerate(t["rows"], start=4):
            for c, v in enumerate(data, start=1):
                sh.cell(row=r, column=c, value=v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_pdf(title, filters_text, user, company, kpis, tables, analysis=None):
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm,
                            rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
                            title=title)
    st = getSampleStyleSheet()
    small = st["BodyText"].clone("small", fontSize=8, leading=10)
    story = []
    for i, line in enumerate(_stamp(title, filters_text, user, company)):
        story.append(Paragraph(escape(line), st["Title"] if i == 0 else small))
    story.append(Spacer(1, 4 * mm))
    if kpis:
        t = Table([[Paragraph(f"<b>{escape(str(k))}</b>", small),
                    Paragraph(escape(str(v)), small)] for k, v in kpis],
                  colWidths=[70 * mm, 60 * mm], hAlign="LEFT")
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey)]))
        story += [t, Spacer(1, 4 * mm)]
    for a in analysis or []:
        story.append(Paragraph(f"<b>{escape(a['headline'])}</b>", st["Heading4"]))
        for label, key in (("What the data shows", "explain"), ("Impact", "impact"),
                           ("Recommendation", "recommendation"), ("Based on", "basis")):
            story.append(Paragraph(f"<b>{label}:</b> {escape(a.get(key, ''))}", small))
        story.append(Spacer(1, 2 * mm))
    for tbl in tables:
        story.append(Paragraph(escape(tbl["title"]), st["Heading3"]))
        data = [[Paragraph(f"<b>{escape(str(h))}</b>", small) for h in tbl["headers"]]]
        data += [[Paragraph(escape(str(v)), small) for v in r] for r in tbl["rows"][:1000]]
        if len(data) == 1:
            data.append([Paragraph("No data", small)] + [""] * (len(tbl["headers"]) - 1))
        t = Table(data, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EFFF")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [t, Spacer(1, 4 * mm)]
    doc.build(story)
    return buf.getvalue()
