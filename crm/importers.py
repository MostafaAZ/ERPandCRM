"""CSV import of leads: parse, validate and create."""
import csv
import io
from datetime import date
from decimal import Decimal, InvalidOperation

from contacts.models import PartnerType
from core.models import Region, Species

from .models import Lead, ProductLine

COLUMNS = {
    # column name (lower case) -> field. Several spellings accepted.
    "title": "name", "name": "name", "lead": "name",
    "company": "company_name", "company_name": "company_name",
    "contact": "contact_name", "contact_name": "contact_name",
    "job_title": "job_title", "email": "email", "phone": "phone", "mobile": "phone",
    "city": "city", "region": "region", "governorate": "region",
    "business_type": "account_type", "account_type": "account_type", "type": "account_type",
    "species": "species", "herd_size": "herd_size", "flock_size": "herd_size",
    "product_line": "product_line", "expected_revenue": "expected_revenue",
    "revenue": "expected_revenue", "expected_close": "expected_close", "source": "source",
    "description": "description", "notes": "description",
}
TEMPLATE_HEADER = ["title", "company", "contact", "job_title", "email", "phone", "city",
                   "region", "business_type", "species", "herd_size", "product_line",
                   "expected_revenue", "expected_close", "source", "notes"]
MAX_ROWS = 2000


def _lookup(model_qs, value, fields):
    v = value.strip().lower()
    for obj in model_qs:
        if any(str(getattr(obj, f, "") or "").strip().lower() == v for f in fields):
            return obj
    return None


def parse(company, fileobj):
    """Return (rows, errors). Each row: {"line", "data", "errors", "label"} where
    ``data`` holds values ready for ``services.create_lead`` as primitive ids
    (so it can be kept in the session)."""
    raw = fileobj.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], ["The file is not UTF-8 text. Save it as “CSV UTF-8” and try again."]
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        return [], ["The file is empty."]
    mapping = {h: COLUMNS.get(h.strip().lower().replace(" ", "_")) for h in reader.fieldnames}
    if "name" not in mapping.values() and "company_name" not in mapping.values():
        return [], ["The file needs a “title” or a “company” column. Columns found: "
                    + ", ".join(reader.fieldnames)]
    regions = list(Region.objects.filter(country=company.country))
    types = list(PartnerType.objects.all())
    lines = list(ProductLine.objects.filter(company=company))
    species = list(Species.objects.all())
    sources = dict(Lead.SOURCES)
    rows = []
    for n, rec in enumerate(reader, start=2):
        if n - 1 > MAX_ROWS:
            break
        vals = {mapping[k]: (v or "").strip() for k, v in rec.items() if k and mapping.get(k)}
        if not any(vals.values()):
            continue
        data, errs = {}, []
        for k in ("company_name", "contact_name", "job_title", "email", "phone", "city",
                  "description"):
            if vals.get(k):
                data[k] = vals[k][:Lead._meta.get_field(k).max_length or 10000]
        data["name"] = (vals.get("name") or vals.get("company_name") or "")[:160]
        if not data["name"]:
            errs.append("no title or company")
        if vals.get("email") and "@" not in vals["email"]:
            errs.append(f"email “{vals['email']}” is not valid")
        if vals.get("region"):
            r = _lookup(regions, vals["region"], ["name", "name_ar"]) or next(
                (r for r in regions if vals["region"].lower() in
                 [a.strip().lower() for a in r.aliases.replace(",", "|").split("|") if a.strip()]), None)
            if r:
                data["region_id"] = r.pk
            else:
                errs.append(f"unknown region “{vals['region']}”")
        if vals.get("account_type"):
            t = _lookup(types, vals["account_type"], ["code", "name", "name_ar"])
            if t:
                data["account_type_id"] = t.pk
            else:
                errs.append(f"unknown business type “{vals['account_type']}”")
        if vals.get("product_line"):
            pl = _lookup(lines, vals["product_line"], ["code", "name"])
            if pl:
                data["product_line_id"] = pl.pk
            else:
                errs.append(f"unknown product line “{vals['product_line']}”")
        if vals.get("species"):
            ids = []
            for name in vals["species"].replace(",", ";").split(";"):
                if not name.strip():
                    continue
                s = _lookup(species, name, ["name", "name_ar"])
                if s:
                    ids.append(s.pk)
                else:
                    errs.append(f"unknown species “{name.strip()}”")
            data["species_ids"] = ids
        if vals.get("herd_size"):
            try:
                data["herd_size"] = int(vals["herd_size"].replace(",", ""))
            except ValueError:
                errs.append("herd size is not a whole number")
        if vals.get("expected_revenue"):
            try:
                data["expected_revenue"] = str(Decimal(vals["expected_revenue"].replace(",", "")))
            except InvalidOperation:
                errs.append("expected revenue is not a number")
        if vals.get("expected_close"):
            try:
                data["expected_close"] = date.fromisoformat(vals["expected_close"]).isoformat()
            except ValueError:
                errs.append("expected close is not a date (YYYY-MM-DD)")
        src = vals.get("source", "").lower()
        data["source"] = src if src in sources else next(
            (k for k, v in sources.items() if v.lower() == src), "import")
        rows.append({"line": n, "data": data, "errors": errs,
                     "label": data["name"] or "(no title)"})
    return rows, []


def to_fields(data):
    """Turn a parsed row back into keyword arguments for ``create_lead``."""
    from datetime import date as d

    out = {k: v for k, v in data.items() if k != "species_ids"}
    if "expected_revenue" in out:
        out["expected_revenue"] = Decimal(out["expected_revenue"])
    if "expected_close" in out:
        out["expected_close"] = d.fromisoformat(out["expected_close"])
    if data.get("species_ids"):
        out["species"] = list(Species.objects.filter(pk__in=data["species_ids"]))
    return out


def template_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(TEMPLATE_HEADER)
    w.writerow(["Broiler vaccination programme", "Example Poultry Farm", "Dr. Example Vet",
                "Farm veterinarian", "vet@example.com", "+20 100 000 0000", "Zagazig",
                "Sharqia", "poultry-farm", "Broilers", "50000", "Vaccines and medicaments",
                "150000", "2027-03-31", "visit", "Met at the farm; wants a quote for ND/IB"])
    return buf.getvalue()
