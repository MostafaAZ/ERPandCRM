"""Optional AI analysis of a dashboard by Claude, for one management
perspective (adapted from the Theis prototype and generalised: the company,
country and currency come from the company record).

The built-in analysis in ``reporting.story`` is always shown first. When an
Anthropic API key is configured, management can ask Claude for a deeper
analysis of the same numbers. Claude receives the dashboard's KPIs, chart
series and extracts of tables marked ``"ai": True`` (products, lots and
totals: no customer or personal data) and returns structured JSON in the
same shape as the built-in analysis. Results are cached for six hours so
repeated views do not call the API again.

The key is read from ANTHROPIC_API_KEY, or from ``anthropic_api_key.txt``
next to manage.py (git-ignored). Without the ``anthropic`` package or a key,
the button is hidden and the built-in analysis stays.
"""
import hashlib
import importlib.util
import json
import logging
import os
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.cache import cache

from .story import PERSPECTIVE_FOCUS, PERSPECTIVES

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
CACHE_SECONDS = 6 * 3600
KEY_FILE = Path(settings.BASE_DIR) / "anthropic_api_key.txt"

SYSTEM = """You are a senior business analyst advising the management of a company that \
imports and distributes animal-health products (veterinary medicines, vaccines, feed \
additives, disinfectants). You analyse figures from the company's ERP.

How the business works:
- Products are held in lots with expiry dates. Stock is picked earliest expiry first. Lots \
inside the near-expiry window are offered to existing customers first; what cannot be sold \
is written off, which needs approval by the General Manager and the QA officer, followed by \
licensed disposal.
- Purchase plans come from demand forecasts and are rounded up to vendor minimum order \
quantities; over-ordering is the main source of expiring stock. The General Manager \
approves purchase plans.
- Value at risk is stock at cost that is near expiry or expired. Projected unsold is the \
part expected to be left at expiry at the current sales rate. Recovered value is \
near-expiry stock sold through accepted offers.

How to write:
- Use only the numbers in the data you are given. Never invent figures, dates, products or \
causes; if the data cannot support a conclusion, say what is missing.
- Quote the key numbers with the currency code given in the data (for example \
"1.2M EGP" or "48,052 EGP").
- Write in a consultant's voice: plain language, present tense, direct, about "the \
company". No hedging filler, no markdown, no emojis.
- Every recommendation must be something management can do in the ERP, with its basis: \
the figures, chart or table and business rule that support it, so the reader can check it.
- Keep every string short: one to three sentences."""

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
        "impacts": {"type": "array", "items": {"type": "string"}},
        "recommendations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "basis": {"type": "string"}},
                "required": ["text", "basis"],
                "additionalProperties": False,
            },
        },
        "risks": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "findings", "impacts", "recommendations", "risks"],
    "additionalProperties": False,
}


class AIUnavailable(Exception):
    """Raised with a message the page can show when AI analysis cannot run."""


def api_key():
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key and KEY_FILE.exists():
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    return key


def available():
    return importlib.util.find_spec("anthropic") is not None and bool(api_key())


def _plain(v):
    if isinstance(v, Decimal):
        return float(round(v, 2))
    if isinstance(v, date):
        return v.isoformat()
    if v is None or isinstance(v, (int, float)):
        return v
    return str(v)


def payload(data, company):
    """The numbers Claude sees."""
    cur = data["currency"]
    start, end = data["period"]
    return {
        "company": company.name, "country": company.country.name, "currency": cur,
        "dashboard": data["title"], "period": f"{start:%d %b %Y} to {end:%d %b %Y}",
        "kpis": [{"name": k.label, "value": k.display(cur), "note": k.hint} for k in
                 data["kpis"]],
        "charts": [{"id": c["id"], "headline": c["headline"], "subtitle": c["subtitle"],
                    "unit": c["unit"], "labels": c["labels"],
                    "series": [{"name": s["name"], "data": [round(v, 2) for v in s["data"]]}
                               for s in c["series"]]} for c in data["charts"]],
        "tables": [{"title": t["title"], "headers": t["headers"],
                    "rows": [[_plain(v) for v in r] for r in t["rows"][:15]]}
                   for t in data["tables"] if t.get("ai")][:4],
    }


def analyse(data, company, perspective, language="en"):
    """Claude's analysis in the shape of ``story.summarise``."""
    if not available():
        raise AIUnavailable("AI analysis is not set up: add an Anthropic API key.")
    body = payload(data, company)
    label = dict(PERSPECTIVES).get(perspective, "Chief Executive")
    request = json.dumps({"p": perspective, "d": body, "l": language}, sort_keys=True)
    key = "ai-analysis:" + hashlib.sha256(request.encode()).hexdigest()
    cached = cache.get(key)
    if cached:
        return cached
    prompt = (f"Write the analysis of this dashboard for the {label} of {company.name}. "
              f"The {label} cares most about {PERSPECTIVE_FOCUS.get(perspective, '')}.\n\n"
              f"Return: a summary of what the dashboard shows; three to five findings in "
              f"order of importance to the {label}; two to four impacts on the company, each "
              f"naming the KPIs it moves; two to four recommendations, each with its basis; "
              f"and one to three risks.\n\n"
              f"Dashboard data (JSON):\n{json.dumps(body, ensure_ascii=False)}")
    if language.startswith("ar"):
        prompt += ("\n\nWrite every text value in clear Modern Standard Arabic. Keep product "
                   "names, lot numbers, document numbers, figures and currency codes exactly "
                   "as they appear in the data.")
    result = _call(prompt)
    result.update(source="ai", model=MODEL, perspective=perspective)
    cache.set(key, result, CACHE_SECONDS)
    return result


def _call(prompt):
    import anthropic

    client = anthropic.Anthropic(api_key=api_key(), timeout=180.0, max_retries=2)
    params = dict(model=MODEL, max_tokens=16000, system=SYSTEM,
                  messages=[{"role": "user", "content": prompt}],
                  output_config={"effort": "medium",
                                 "format": {"type": "json_schema", "schema": SCHEMA}})
    try:
        try:
            # Server-side fallback re-runs a declined request on another model.
            response = client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
        except anthropic.BadRequestError:
            response = client.messages.create(**params)
    except anthropic.AuthenticationError:
        raise AIUnavailable("The Anthropic API key was rejected. Check the key.") from None
    except anthropic.RateLimitError:
        raise AIUnavailable("Claude is busy (rate limit). Try again in a minute.") from None
    except anthropic.APIConnectionError:
        raise AIUnavailable("Could not reach Claude. Check the internet connection.") from None
    except anthropic.APIStatusError as e:
        log.warning("Claude API error %s: %s", e.status_code, e.message)
        raise AIUnavailable(f"Claude returned an error ({e.status_code}).") from None
    if response.stop_reason == "refusal":
        raise AIUnavailable("Claude declined to analyse this data.")
    if response.stop_reason == "max_tokens":
        raise AIUnavailable("The analysis was cut short. Try a shorter period.")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        raise AIUnavailable("Claude's answer could not be read. Try again.") from None
    return {k: out.get(k) or ([] if k != "summary" else "") for k in SCHEMA["required"]}
