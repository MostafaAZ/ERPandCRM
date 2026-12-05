"""One-tap contact links: phone call, WhatsApp chat and map.

Plain links only; the CRM does not send messages (see PLAN.md)."""
import re
from urllib.parse import quote

# International dialling codes for countries the product is sold in. The
# foundation's Country has no dialling code yet (FOUNDATION_REQUESTS 7).
DIAL_CODES = {"EG": "20", "SA": "966", "AE": "971", "KW": "965", "QA": "974", "BH": "973",
              "OM": "968", "JO": "962", "LB": "961", "IQ": "964", "SD": "249", "LY": "218",
              "TN": "216", "DZ": "213", "MA": "212", "YE": "967", "SY": "963", "PS": "970",
              "TR": "90", "GB": "44", "US": "1", "DE": "49", "FR": "33", "NL": "31"}


def tel_href(number):
    cleaned = re.sub(r"[^\d+]", "", number or "")
    return f"tel:{cleaned}" if len(re.sub(r"\D", "", cleaned)) >= 5 else ""


def wa_number(number, country_code=""):
    """Digits in international form for a WhatsApp link, or ''."""
    raw = (number or "").strip()
    digits = re.sub(r"\D", "", raw)
    if len(digits) < 7:
        return ""
    if raw.startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    dial = DIAL_CODES.get((country_code or "").upper(), "")
    if digits.startswith("0") and dial:
        return dial + digits[1:]
    if dial and digits.startswith(dial):
        return digits
    return (dial + digits) if dial else ""


def wa_href(number, country_code=""):
    n = wa_number(number, country_code)
    return f"https://wa.me/{n}" if n else ""


def map_href(lat=None, lon=None, address=""):
    if lat is not None and lon is not None:
        return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    address = (address or "").strip(" ,")
    if address:
        return f"https://www.google.com/maps/search/?api=1&query={quote(address)}"
    return ""


def links_for(partner=None, phone="", company=None):
    """{"tel", "wa", "map", "phone"} for a partner (its own number, else the
    first contact person's) or a bare phone number."""
    country = ""
    lat = lon = None
    address = ""
    if partner is not None:
        phone = phone or partner.mobile or partner.phone
        if not phone:
            child = partner.children.exclude(mobile="", phone="").first() \
                if partner.pk else None
            if child:
                phone = child.mobile or child.phone
        country = partner.country.code if partner.country_id else ""
        lat, lon = partner.latitude, partner.longitude
        address = ", ".join(x for x in [partner.street, partner.city,
                                        str(partner.region) if partner.region_id else "",
                                        partner.country.name if partner.country_id else ""]
                            if x)
        if not (partner.street or partner.city):
            address = ""
    if not country and company is not None and company.country_id:
        country = company.country.code
    return {"phone": phone or "", "tel": tel_href(phone), "wa": wa_href(phone, country),
            "map": map_href(lat, lon, address)}
