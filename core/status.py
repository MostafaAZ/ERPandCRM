"""One colour scale for every status in the ERP and CRM.

    draft      grey   not started yet
    waiting    amber  needs someone (approval, stock, a customer)
    progress   blue   under way
    done       green  finished well
    stopped    red    cancelled, rejected, blocked, expired

``tone(code)`` maps a state code to its tone. Apps with their own codes add
them with ``register_tones({"my_state": "waiting"})``.
"""
TONES = {
    "draft": "draft", "quotation": "draft", "rfq": "draft", "new": "draft", "not_paid": "draft",
    "low": "draft", "none": "draft", "nothing": "draft",
    "waiting": "waiting", "to_approve": "waiting", "pending": "waiting",
    "awaiting_approval": "waiting", "quarantine": "waiting", "near_expiry": "waiting",
    "partial": "waiting", "returned": "waiting", "open": "waiting", "medium": "waiting",
    "recount": "waiting", "to_invoice": "waiting", "to_bill": "waiting",
    "sent": "progress", "ready": "progress", "assigned": "progress", "in_progress": "progress",
    "submitted": "progress", "confirmed": "progress", "purchase": "progress", "sale": "progress",
    "in_payment": "progress", "qualified": "progress",
    "posted": "done", "done": "done", "approved": "done", "released": "done", "passed": "done",
    "paid": "done", "within": "done", "won": "done", "invoiced": "done", "closed": "done",
    "disposed": "done", "reversed": "draft",
    "cancelled": "stopped", "cancel": "stopped", "rejected": "stopped", "failed": "stopped",
    "expired": "stopped", "recalled": "stopped", "blocked": "stopped", "high": "stopped",
    "flagged": "stopped", "lost": "stopped",
}
LABELS = {"draft": "Draft", "waiting": "Waiting", "progress": "In progress", "done": "Done",
          "stopped": "Cancelled or blocked"}


def register_tones(mapping):
    TONES.update(mapping)


def tone(code):
    return TONES.get(str(code or "").lower(), "draft")
