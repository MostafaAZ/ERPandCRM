"""Signals other apps listen to.

``invoice_changed(sender=Invoice, invoice)``: an invoice, bill or credit note
was created, validated or cancelled. Purchase and sales use it to update the
billed or invoiced quantities of their orders.
"""
from django.dispatch import Signal

invoice_changed = Signal()
