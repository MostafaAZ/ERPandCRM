"""Exports access, names and assignment data for the handbook.

Run with: HANDBOOK_OUT=dir python manage.py shell < tools/handbook/data.py"""
import json, os
from django.test import RequestFactory
from django.apps import apps
from core.models import User, Company
from core import registry
from core.context_processors import build_nav
from crm.models import *
out = {}
rf = RequestFactory(); company = Company.objects.first()
acc = []
for u in User.objects.order_by('pk'):
    r = rf.get('/'); r.user = u; r.company = company
    secs = build_nav(r)
    acc.append({"email": u.email, "name": u.get_full_name(), "roles": [x.name for x in u.roles.all()],
                "superuser": u.is_superuser,
                "modules": [{"title": s["title"], "pages": [i["label"] for i in s["items"]]} for s in secs]})
out["access"] = acc
out["roles"] = [{"code": k, **v} for k, v in sorted(registry.ROLES.items(), key=lambda x: x[1]["order"])]
out["nav"] = [{"key": s.key, "title": s.title, "items": [{"label": i.label, "group": getattr(i, "group", "")} for i in s.items]}
              for s in sorted(registry.NAV.values(), key=lambda s: s.order)]
out["rules"] = [{"key": r.key, "name": r.name, "default": str(r.default), "unit": r.unit, "module": r.module} for r in registry.RULES.values()]
st = []
for label, model, field in [("Sales order", "sales.SaleOrder", "state"), ("Purchase order", "purchase.PurchaseOrder", "state"),
        ("Transfer (receipt, delivery...)", "inventory.Picking", "state"), ("Transfer type", "inventory.Picking", "kind"),
        ("Quality check", "inventory.QualityCheck", "state"), ("Stock count", "inventory.StockCount", "state"),
        ("Write-off", "inventory.Scrap", "state"), ("Lot hold", "inventory.Lot", "hold"),
        ("Invoice", "accounting.Invoice", "state"), ("Invoice type", "accounting.Invoice", "kind"),
        ("Purchase plan", "planning.PurchasePlan", "state"), ("Lead type", "crm.Lead", "kind"),
        ("Account status", "crm.AccountProfile", "status"), ("Campaign status", "crm.Campaign", "status"),
        ("Campaign type", "crm.Campaign", "kind"), ("Campaign target", "crm.CampaignTarget", "status"),
        ("Licence", "contacts.PartnerLicence", "status"), ("Registration", "products.ProductRegistration", "status")]:
    f = apps.get_model(model)._meta.get_field(field)
    st.append({"what": label, "values": [str(v) for k, v in (f.choices or [])]})
out["statuses"] = st
out["stages"] = [{"team": str(s.team) if s.team_id else "All teams", "name": s.name, "prob": s.probability} for s in Stage.objects.all()]
out["activity_types"] = [a.name for a in ActivityType.objects.all()]
out["teams"] = [{"name": t.name, "leader": str(t.leader), "line": str(t.product_line), "regions": [str(r) for r in t.regions.all()],
                 "members": [{"user": str(m.user), "regions": [str(r) for r in m.regions.all()] or ["(team territory)"],
                              "auto": m.auto_assign, "max": m.max_open} for m in t.members.all()]} for t in SalesTeam.objects.all()]
out["arules"] = [{"seq": r.sequence, "name": r.name, "regions": [str(x) for x in r.regions.all()], "line": str(r.product_line or "any"),
                  "types": [str(x) for x in r.account_types.all()], "score": r.min_score, "team": str(r.team), "user": str(r.user or "")} for r in AssignmentRule.objects.all()]
out["reps"] = [{"account": str(r.account.partner), "line": str(r.product_line), "rep": str(r.user), "contact_sp": str(r.account.partner.salesperson or "—")} for r in AccountRep.objects.all()]
out["aplans"] = [{"name": str(p), "steps": [{"summary": s.summary, "days": s.days_after, "to": s.get_assign_to_display(), "user": str(s.user or "")} for s in p.steps.all()]} for p in ActivityPlan.objects.all()]
out["leads"] = [{"num": l.number, "name": l.name, "kind": l.get_kind_display(), "owner": str(l.user or "—"), "team": str(l.team or "—"),
                 "region": str(l.region or "—"), "line": str(l.product_line or "—"), "active": l.active} for l in Lead.objects.filter(active=True, kind="lead")]
json.dump(out, open(os.path.join(os.environ["HANDBOOK_OUT"], "data.json"), "w"), indent=1)
print({k: len(v) for k, v in out.items()})
