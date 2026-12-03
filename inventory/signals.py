"""Signals other apps listen to, so inventory never imports them.

``stock_valued(sender=ValuationLayer, layer, move, kind)`` after a valuation
layer is created. ``kind``: receipt, delivery, return_in, return_out, scrap,
adjustment, landed_cost, internal. For a landed cost the extra arguments
``in_stock`` and ``sold`` give the split of the amount.

``picking_done(sender=Picking, picking)`` after a transfer is validated
(purchase and sales update their received and delivered quantities).
"""
from django.dispatch import Signal

stock_valued = Signal()
picking_done = Signal()
