"""Built-in analysis of a dashboard for one management perspective.

It is computed from the numbers with fixed rules, so it is always available,
offline and repeatable. ``reporting.ai`` can replace it with Claude's
analysis of the same data. Both return the same shape:

    {"summary": str, "findings": [str], "impacts": [str],
     "recommendations": [{"text", "basis"}], "risks": [str], "source": "rules"}
"""
from django.utils.translation import gettext_noop as N_

PERSPECTIVES = [("ceo", N_("Chief Executive")), ("cfo", N_("Finance")),
                ("gm", N_("General Manager"))]
PERSPECTIVE_FOCUS = {
    "ceo": "the overall picture: sales and margin, how much value expiring stock puts at "
           "risk, how much of it is recovered, and where the next risk sits",
    "cfo": "money: write-off losses, cash tied up in slow stock, recovered value and "
           "overdue receivables",
    "gm": "control: purchase plans and forecast accuracy, near-expiry follow-up, write-off "
          "approvals and stock cover",
}
ROLE_PERSPECTIVE = [("management", "ceo"), ("finance", "cfo"), ("gm", "gm")]


def default_perspective(user):
    for role, p in ROLE_PERSPECTIVE:
        if user.has_role(role):
            return p
    return "ceo"


def _m(v, cur):
    v = float(v or 0)
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:,.2f}M {cur}"
    if abs(v) >= 10_000:
        return f"{v / 1000:,.0f}K {cur}"
    return f"{v:,.0f} {cur}"


def summarise(data, perspective="ceo"):
    if data["key"] == "executive":
        return _executive(data, perspective)
    if data["key"] == "stock":
        return _stock(data, perspective)
    return _writeoffs(data, perspective)


def _k(data):
    return {k.key: k.value for k in data["kpis"]}


def _executive(data, perspective):
    k, cur, days = _k(data), data["currency"], data["days"]
    f = data["facts"]
    findings, impacts, recs, risks = [], [], [], []
    summary = (f"In the last {days} days the company invoiced {_m(k['sales'], cur)}"
               + (f" at a {k['margin']}% gross margin" if k["margin"] is not None else "")
               + f". Stock is worth {_m(k['stock'], cur)} at cost, of which "
               f"{_m(k['risk'], cur)} is near expiry or expired.")
    if k["unsold"]:
        worst = max(f["var"], key=lambda r: r["unsold_value"])
        findings.append(f"{_m(k['unsold'], cur)} of stock is projected to be left unsold at "
                        f"expiry; the largest is {worst['product'].name} lot "
                        f"{worst['lot'].name} ({_m(worst['unsold_value'], cur)}).")
        recs.append({"text": f"Offer {worst['product'].name} lot {worst['lot'].name} to "
                             f"existing customers now, before it falls below the minimum "
                             f"sellable shelf life.",
                     "basis": "Value at risk by lot: projected unsold quantity at the "
                              "12-month sales rate, earliest expiry sold first."})
        impacts.append("Unsold stock at expiry becomes write-off value and lowers gross "
                       "margin; every unit offered in time raises recovered value.")
    elif k["risk"]:
        findings.append(f"{_m(k['risk'], cur)} is inside the near-expiry window, but sales "
                        f"at the current rate are projected to clear it.")
    else:
        findings.append("No stock is inside the near-expiry window.")
    if k["writeoff"]:
        findings.append(f"Write-offs cost {_m(k['writeoff'], cur)} in the period"
                        + (f"; {k['recovered_share']}% of the at-risk value that was dealt "
                           f"with was recovered through offers." if
                           k["recovered_share"] is not None else "."))
    if k["accuracy"] is not None:
        good = k["accuracy"] >= f["low_accuracy"]
        findings.append(f"Forecast accuracy over the last six complete months is "
                        f"{k['accuracy']}%" + ("." if good else
                                               ", below the confidence threshold."))
        if not good:
            recs.append({"text": "Review the forecasts of the products with the largest "
                                 "error before approving the next purchase plan.",
                         "basis": f"Forecast accuracy below {f['low_accuracy']}% (rule: low "
                                  f"forecast confidence)."})
            impacts.append("Low forecast accuracy leads to over-ordering, which feeds the "
                           "next round of near-expiry stock.")
    slow = [r for r in f["health"] if r["cover"] is not None and r["cover"] > 365]
    if slow:
        top = max(slow, key=lambda r: r["value"])
        findings.append(f"{len(slow)} product(s) hold more than a year of cover; "
                        f"{top['product'].name} ties up {_m(top['value'], cur)}.")
        recs.append({"text": f"Hold new purchases of {top['product'].name} until cover "
                             f"falls below the plan's coverage.",
                     "basis": f"Days of cover {top['cover']} (on hand ÷ average daily sales "
                              f"over {days} days)."})
    if k["overdue"]:
        findings.append(f"Overdue receivables stand at {_m(k['overdue'], cur)}.")
        impacts.append("Overdue receivables tie up cash and raise credit risk.")
        if perspective == "cfo":
            recs.insert(0, {"text": "Chase the oldest overdue customers and review their "
                                    "credit terms.",
                            "basis": "Aged receivables (accounting reports)."})
    if perspective == "gm" and k["writeoff"]:
        recs.append({"text": "Check that every approved write-off has a disposal "
                             "certificate.",
                     "basis": "Write-offs and recovery report."})
    if f["risk_pct"] is not None and f["risk_pct"] >= 10:
        risks.append(f"{f['risk_pct']}% of stock value is near expiry or expired.")
    if not risks and k["unsold"]:
        risks.append("Projected unsold stock will turn into write-offs if no customer "
                     "takes it.")
    return {"summary": summary, "findings": findings, "impacts": impacts,
            "recommendations": recs, "risks": risks, "source": "rules"}


def _stock(data, perspective):
    k, cur, days = _k(data), data["currency"], data["days"]
    f = data["facts"]
    findings, recs = [], []
    summary = (f"Stock is worth {_m(k['stock'], cur)} at cost; {_m(k['risk'], cur)} is near "
               f"expiry or expired and {_m(k['unsold'], cur)} is projected to stay unsold.")
    if k["no_sales"]:
        findings.append(f"{k['no_sales']:.0f} product(s) in stock sold nothing in the last "
                        f"{days} days.")
        recs.append({"text": "Ask sales to offer the products with no sales to existing "
                             "customers, starting with the most valuable.",
                     "basis": "Stock health by product: sold quantity zero."})
    if k["long_cover"]:
        findings.append(f"{k['long_cover']:.0f} product(s) hold more than a year of cover.")
    top = f["health"][0] if f["health"] else None
    if top:
        findings.append(f"{top['product'].name} holds the most value "
                        f"({_m(top['value'], cur)})"
                        + (f" with {top['cover']} days of cover." if top["cover"] is not None
                           else " and no recent sales."))
    return {"summary": summary, "findings": findings, "impacts": [],
            "recommendations": recs, "risks": [], "source": "rules"}


def _writeoffs(data, perspective):
    k, cur = _k(data), data["currency"]
    findings, recs = [], []
    summary = (f"Write-offs cost {_m(k['writeoff'], cur)} in the period, against "
               f"{_m(k['recovered'], cur)} recovered through offers to customers.")
    if k["awaiting"]:
        findings.append(f"{k['awaiting']:.0f} approved write-off(s) still await disposal.")
        recs.append({"text": "Arrange licensed disposal and record the certificates.",
                     "basis": "Write-offs in the state 'awaiting disposal'."})
    if k["recovered_share"] is not None:
        findings.append(f"Recovered share: {k['recovered_share']}%.")
    return {"summary": summary, "findings": findings, "impacts": [],
            "recommendations": recs, "risks": [], "source": "rules"}


def as_paragraphs(story):
    """Plain paragraphs for the PDF export."""
    out = [story["summary"]]
    out += [f"• {x}" for x in story["findings"]]
    out += [f"Impact: {x}" for x in story["impacts"]]
    out += [f"Recommendation: {r['text']} (Basis: {r['basis']})"
            for r in story["recommendations"]]
    out += [f"Risk: {x}" for x in story["risks"]]
    return out

