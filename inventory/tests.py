from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from contacts.models import Partner
from core.models import ReasonCode
from core.testing import FoundationTestCase, make_user
from products.models import Product, ProductCategory, StorageCondition

from . import services as S
from .models import (ExpiryAlert, LandedCost, LandedCostLine, Location, Lot, Picking,
                     QualityCheck, Quant, Scrap, StockCount, StockCountLine, StockMove,
                     ValuationLayer)
from .signals import stock_valued

TODAY = timezone.localdate


def days(n):
    return TODAY() + timedelta(days=n)


class InventoryTestCase(FoundationTestCase):
    def setUp(self):
        self.user = self.users["inventory"]
        self.qa = self.users["qa"]
        self.wh = S.create_warehouse(self.company, "Main", "MN", self.user)
        self.cat = ProductCategory.objects.create(name="Pharma", is_regulated=False,
                                                  is_expiring=True)
        self.avg_cat = ProductCategory.objects.create(name="Additives", is_expiring=True,
                                                      cost_method=ProductCategory.AVERAGE)
        self.drug = Product.objects.create(
            company=self.company, sku="D1", name="Drug", category=self.cat, uom=self.unit,
            standard_cost=10, list_price=20, shelf_life_days=720,
            min_shelf_life_on_sale_days=30, min_shelf_life_on_receipt_days=200)
        self.vaccine = Product.objects.create(
            company=self.company, sku="V1", name="Vaccine", category=self.cat, uom=self.unit,
            storage=StorageCondition.REFRIGERATED, standard_cost=50, list_price=90,
            shelf_life_days=540, min_shelf_life_on_sale_days=60,
            min_shelf_life_on_receipt_days=100)
        self.vendor = Partner.objects.create(company=self.company, name="Vendor",
                                             is_vendor=True)
        self.customer = Partner.objects.create(company=self.company, name="Farm",
                                               is_customer=True, cold_chain_capable=True)
        self.reason = ReasonCode.objects.create(kind="write-off", code="expired",
                                                label="Expired")
        self.var_reason = ReasonCode.objects.create(kind="count-variance", code="damaged",
                                                    label="Damaged")

    # helpers ---------------------------------------------------------------
    def receive(self, product, lots, price=None, release=True):
        """lots: [(name, qty, expiry)] -> picking. Released by QA unless told."""
        p = S.create_picking(self.company, Picking.RECEIPT, self.wh,
                             [{"product": product, "quantity": sum(q for _, q, _ in lots),
                               "price_unit": price if price is not None
                               else product.standard_cost}],
                             user=self.user, partner=self.vendor)
        S.set_receipt_lots(p.moves.get(), [{"lot_name": n, "quantity": q, "expiry_date": e}
                                           for n, q, e in lots])
        S.validate_picking(self.user, p)
        if release:
            for qc in p.quality_checks.all():
                S.inspect(self.qa, qc, approved=qc.quantity, rejected=0)
        return p

    def deliver(self, product, qty, customer=None, validate=True):
        p = S.create_picking(self.company, Picking.DELIVERY, self.wh,
                             [{"product": product, "quantity": qty}], user=self.user,
                             partner=customer or self.customer)
        if validate:
            if p.needs_cold_chain_check:
                p.cold_chain_checked = True
                p.save()
            S.validate_picking(self.user, p)
        return p

    def lot(self, name):
        return Lot.objects.get(name=name)


class LocationAndLotTests(InventoryTestCase):
    def test_warehouse_has_standard_locations(self):
        self.assertTrue(self.wh.cold_location.storage == StorageCondition.REFRIGERATED)
        self.assertTrue(self.wh.quarantine_location.is_quarantine)
        self.assertEqual(self.wh.putaway_for(self.vaccine), self.wh.cold_location)
        self.assertEqual(self.wh.quarantine_for(self.vaccine), self.wh.cold_quarantine_location)
        self.assertEqual(self.wh.putaway_for(self.drug), self.wh.stock_location)

    def test_storage_compatibility(self):
        A, C, R, F = (StorageCondition.AMBIENT, StorageCondition.COOL,
                      StorageCondition.REFRIGERATED, StorageCondition.FROZEN)
        self.assertTrue(S.storage_compatible(A, R))
        self.assertFalse(S.storage_compatible(A, F))
        self.assertTrue(S.storage_compatible(C, R))
        self.assertFalse(S.storage_compatible(R, A))
        self.assertFalse(S.storage_compatible(F, R))
        with self.assertRaises(ValidationError):
            S.move_stock(self.user, self.company, self.vaccine, 1,
                         S.virtual_location(self.company, Location.LOSS), self.wh.stock_location)

    def test_lot_dates_are_validated(self):
        with self.assertRaises(ValidationError):  # expiry required
            S.validate_lot_dates(self.drug, None)
        with self.assertRaises(ValidationError):  # expired
            S.validate_lot_dates(self.drug, days(-1))
        with self.assertRaises(ValidationError):  # expiry before manufacture
            S.validate_lot_dates(self.drug, days(10), days(-1) + timedelta(days=20))
        S.validate_lot_dates(self.drug, days(10), days(-100))

    def test_receipt_needs_lot_numbers(self):
        p = S.create_picking(self.company, Picking.RECEIPT, self.wh,
                             [{"product": self.drug, "quantity": 5}], user=self.user)
        with self.assertRaises(ValidationError):
            S.set_receipt_lots(p.moves.get(), [{"lot_name": "", "quantity": 5,
                                                "expiry_date": days(400)}])


class QualityTests(InventoryTestCase):
    def test_receipt_lands_in_quarantine_and_is_not_sellable(self):
        self.receive(self.vaccine, [("V-A", 10, days(400))], release=False)
        q = Quant.objects.get(lot__name="V-A")
        self.assertEqual(q.location, self.wh.cold_quarantine_location)
        self.assertEqual(S.available_to_sell(self.company, self.vaccine), 0)
        qc = QualityCheck.objects.get()
        self.assertEqual(qc.state, QualityCheck.PENDING)
        S.inspect(self.qa, qc, approved=10, rejected=0)
        self.assertEqual(Quant.objects.get(lot__name="V-A", quantity__gt=0).location,
                         self.wh.cold_location)
        self.assertEqual(S.available_to_sell(self.company, self.vaccine), 10)

    def test_partial_rejection_requests_write_off(self):
        self.receive(self.drug, [("D-A", 10, days(400))], release=False)
        qc = QualityCheck.objects.get()
        with self.assertRaises(ValidationError):  # must add up
            S.inspect(self.qa, qc, approved=5, rejected=4)
        with self.assertRaises(ValidationError):  # reason needed
            S.inspect(self.qa, qc, approved=6, rejected=4)
        reason = ReasonCode.objects.create(kind="qa-reject", code="damaged", label="Damaged")
        S.inspect(self.qa, qc, approved=6, rejected=4, reason=reason,
                  disposition=QualityCheck.SCRAP)
        qc.refresh_from_db()
        self.assertEqual(qc.state, QualityCheck.PARTIAL)
        scrap = Scrap.objects.get()
        self.assertEqual(scrap.quantity, 4)
        self.assertEqual(S.available_to_sell(self.company, self.drug), 6)

    def test_cold_chain_break_cannot_be_released(self):
        self.receive(self.vaccine, [("V-B", 5, days(400))], release=False)
        with self.assertRaises(ValidationError):
            S.inspect(self.qa, QualityCheck.objects.get(), approved=5, rejected=0,
                      storage_ok=False)

    def test_low_shelf_life_on_receipt_is_flagged(self):
        self.receive(self.drug, [("D-LOW", 5, days(100))], release=False)
        self.assertTrue(QualityCheck.objects.get().low_shelf_life)
        self.assertTrue(ExpiryAlert.objects.filter(kind=ExpiryAlert.LOW_SHELF_RECEIPT).exists())


class FefoTests(InventoryTestCase):
    def test_delivery_reserves_earliest_sellable_expiry_first(self):
        self.receive(self.drug, [("LATE", 10, days(500)), ("EARLY", 10, days(200)),
                                 ("TOO-SHORT", 10, days(20))])
        p = self.deliver(self.drug, 15, validate=False)
        lines = {ln.lot.name: ln.quantity for ln in p.moves.get().lines.all()}
        self.assertEqual(lines, {"EARLY": 10, "LATE": 5})
        self.assertEqual(p.state, Picking.READY)

    def test_shortage_leaves_delivery_waiting_and_backorders(self):
        self.receive(self.drug, [("A", 4, days(300))])
        p = self.deliver(self.drug, 10, validate=False)
        self.assertEqual(p.moves.get().state, StockMove.PARTIAL)
        S.validate_picking(self.user, p)
        back = Picking.objects.get(backorder_of=p)
        self.assertEqual(back.moves.get().quantity, 6)

    def test_blocked_and_quarantined_lots_are_not_reserved(self):
        self.receive(self.drug, [("OK", 5, days(300)), ("BAD", 5, days(200))])
        Lot.objects.filter(name="BAD").update(hold=Lot.BLOCKED)
        self.receive(self.drug, [("Q", 5, days(100))], release=False)
        self.assertEqual(S.available_to_sell(self.company, self.drug), 5)

    def test_cold_chain_delivery_needs_check(self):
        self.receive(self.vaccine, [("V", 5, days(300))])
        p = self.deliver(self.vaccine, 2, validate=False)
        with self.assertRaises(ValidationError):
            S.validate_picking(self.user, p)
        p.cold_chain_checked = True
        p.save()
        S.validate_picking(self.user, p)
        self.assertEqual(S.stock_on_hand(self.company, self.vaccine), 3)

    def test_customer_return_goes_to_quarantine(self):
        self.receive(self.drug, [("R", 10, days(300))])
        d = self.deliver(self.drug, 4)
        ret = S.create_return(self.user, d, [(d.moves.get().lines.get(), 2)])
        S.validate_picking(self.user, ret)
        self.assertEqual(Quant.objects.get(location=self.wh.quarantine_location).quantity, 2)
        self.assertEqual(QualityCheck.objects.filter(kind=QualityCheck.RETURN).count(), 1)


class CountTests(InventoryTestCase):
    def setUp(self):
        super().setUp()
        self.receive(self.drug, [("C1", 100, days(300)), ("C2", 100, days(400))])
        self.count = S.schedule_count(self.user, self.company, warehouse=self.wh,
                                      assigned_to=self.users["warehouse"])
        self.l1 = self.count.lines.get(lot__name="C1")
        self.l2 = self.count.lines.get(lot__name="C2")

    def test_count_freezes_stock(self):
        self.assertEqual(self.count.state, StockCount.IN_PROGRESS)
        self.assertEqual(S.available_to_sell(self.company, self.drug), 0)
        with self.assertRaises(ValidationError):
            S.move_stock(self.user, self.company, self.drug, 1, self.wh.stock_location,
                         self.wh.cold_location, lot=self.lot("C1"))

    def test_within_tolerance_posts_and_closes(self):
        S.submit_count(self.user, self.count, {self.l1.pk: {"counted": 99},
                                               self.l2.pk: {"counted": 100}})
        self.count.refresh_from_db()
        self.assertEqual(self.count.state, StockCount.CLOSED)
        self.assertEqual(self.lot("C1").qty_on_hand, 99)
        self.assertEqual(self.count.accuracy, Decimal("50.00"))
        self.assertEqual(S.available_to_sell(self.company, self.drug), 199)

    def test_large_variance_is_flagged_and_needs_gm_approval(self):
        from core.models import BusinessRule
        BusinessRule.objects.update_or_create(company=self.company, key="count_approval_value",
                                              defaults={"value": 100})
        S.submit_count(self.user, self.count, {self.l1.pk: {"counted": 80},
                                               self.l2.pk: {"counted": 99}})
        self.l1.refresh_from_db()
        self.assertEqual(self.l1.state, StockCountLine.FLAGGED)
        with self.assertRaises(ValidationError):
            S.reconcile_count(self.user, self.count, {})
        S.reconcile_count(self.user, self.count,
                          {self.l1.pk: {"action": "post", "reason": self.var_reason}})
        self.l1.refresh_from_db()
        self.assertEqual(self.l1.state, StockCountLine.AWAITING)  # 20 × 10 = 200 ≥ 100
        self.assertEqual(self.lot("C1").qty_on_hand, 100)
        S.decide_adjustment(self.users["gm"], self.l1, True, "ok")
        self.assertEqual(self.lot("C1").qty_on_hand, 80)
        self.count.refresh_from_db()
        self.assertEqual(self.count.state, StockCount.CLOSED)

    def test_recount_reopens_the_count(self):
        S.submit_count(self.user, self.count, {self.l1.pk: {"counted": 50},
                                               self.l2.pk: {"counted": 100}})
        S.reconcile_count(self.user, self.count, {self.l1.pk: {"action": "recount"}})
        self.count.refresh_from_db()
        self.assertEqual(self.count.state, StockCount.IN_PROGRESS)

    def test_count_sheet_is_blind(self):
        c = self.client_for("warehouse")
        self.count.assigned_to = self.users["warehouse"]
        self.count.save()
        html = c.get(self.count.get_absolute_url()).content.decode()
        sheet = html[html.index("<main"):]
        self.assertIn("C1", sheet)
        self.assertNotIn("100", sheet.replace("1000", ""))


class ScrapTests(InventoryTestCase):
    def setUp(self):
        super().setUp()
        self.receive(self.drug, [("S1", 10, days(300))])
        self.loc = self.wh.stock_location
        self.scrap = S.request_scrap(self.user, self.company, self.drug, 4, self.loc,
                                     reason=self.reason, lot=self.lot("S1"))

    def test_request_blocks_stock(self):
        self.assertEqual(S.available_to_sell(self.company, self.drug), 6)
        with self.assertRaises(ValidationError):
            S.request_scrap(self.user, self.company, self.drug, 7, self.loc,
                            reason=self.reason, lot=self.lot("S1"))

    def test_needs_gm_and_qa_from_two_people(self):
        both = make_user(self.company, "gm", "qa", email="both@x.test")
        S.approve_scrap(both, self.scrap)
        with self.assertRaises(ValidationError):
            S.approve_scrap(both, self.scrap)
        self.scrap.refresh_from_db()
        self.assertEqual(self.scrap.state, Scrap.PENDING)
        S.approve_scrap(self.users["qa"], self.scrap)
        self.scrap.refresh_from_db()
        self.assertEqual(self.scrap.state, Scrap.APPROVED)
        self.assertEqual(self.lot("S1").qty_on_hand, 6)
        self.assertEqual(self.scrap.value, Decimal("40.00"))
        S.record_disposal(self.user, self.scrap, TODAY(), 150, "CERT-1")
        self.assertEqual(Scrap.objects.get().state, Scrap.DISPOSED)

    def test_rejected_stays_blocked_until_cancelled(self):
        S.reject_scrap(self.users["gm"], self.scrap, "Sell it first")
        self.assertEqual(S.available_to_sell(self.company, self.drug), 6)
        S.cancel_scrap(self.user, self.scrap)
        self.assertEqual(S.available_to_sell(self.company, self.drug), 10)


class ValuationTests(InventoryTestCase):
    def test_fifo(self):
        self.receive(self.drug, [("F1", 10, days(300))], price=10)
        self.receive(self.drug, [("F2", 10, days(200))], price=14)
        self.deliver(self.drug, 12)  # FEFO takes F2 (14) first, FIFO costs by receipt order
        out = ValuationLayer.objects.filter(quantity__lt=0).get()
        self.assertEqual(out.value, Decimal("-128.00"))  # 10×10 + 2×14
        self.assertEqual(S.stock_value(self.company, self.drug), Decimal("112.00"))

    def test_average(self):
        self.drug.category = self.avg_cat
        self.drug.save()
        self.receive(self.drug, [("A1", 10, days(300))], price=10)
        self.receive(self.drug, [("A2", 30, days(400))], price=14)
        self.drug.refresh_from_db()
        self.assertEqual(self.drug.standard_cost, Decimal("13.0000"))
        self.deliver(self.drug, 20)
        self.assertEqual(ValuationLayer.objects.get(quantity__lt=0).value, Decimal("-260.00"))
        self.assertEqual(S.stock_value(self.company, self.drug), Decimal("260.00"))

    def test_valuation_signal(self):
        seen = []

        def handler(sender, layer, move, kind, **kw):
            seen.append(kind)
        stock_valued.connect(handler)
        try:
            self.receive(self.drug, [("G1", 5, days(300))])
            self.deliver(self.drug, 2)
        finally:
            stock_valued.disconnect(handler)
        self.assertEqual(seen, ["receipt", "delivery"])  # QA release is internal: no value

    def test_landed_cost_split_between_stock_and_sold(self):
        p = self.receive(self.drug, [("L1", 10, days(300))], price=10)
        self.deliver(self.drug, 4)
        lc = LandedCost.objects.create(company=self.company, name="LC1",
                                       split_method=LandedCost.QUANTITY,
                                       created_by=self.user)
        lc.pickings.add(p)
        LandedCostLine.objects.create(landed_cost=lc, cost_type="freight", amount=50)
        S.post_landed_cost(self.user, lc)
        alloc = lc.allocations.get()
        self.assertEqual(alloc.in_stock_amount, Decimal("30.00"))
        self.assertEqual(alloc.sold_amount, Decimal("20.00"))
        self.assertEqual(S.stock_value(self.company, self.drug), Decimal("90.00"))


class ExpiryAndRecallTests(InventoryTestCase):
    def test_expiry_scan_and_near_expiry_lots(self):
        self.receive(self.drug, [("NEAR", 5, days(100)), ("FAR", 5, days(600)),
                                 ("SHORT", 5, days(10))])
        out = S.run_expiry_scan(self.company)
        self.assertEqual(out["near_expiry"], 2)  # NEAR and SHORT (inside 180 days)
        self.assertEqual(out["below_min"], 1)  # SHORT is under 30 days
        names = [lt.name for lt in S.near_expiry_lots(self.company)]
        self.assertEqual(names, ["NEAR"])  # SHORT can no longer be sold
        Lot.objects.filter(name="FAR").update(expiry_date=days(-1))
        self.assertEqual(S.run_expiry_scan(self.company)["expired"], 1)

    def test_near_expiry_lots_respect_customer(self):
        self.receive(self.vaccine, [("VN", 5, days(100))])
        self.assertEqual(len(S.near_expiry_lots(self.company, customer=self.customer)), 1)
        self.customer.cold_chain_capable = False
        self.customer.save()
        self.assertEqual(S.near_expiry_lots(self.company, customer=self.customer), [])
        with self.assertRaises(ValidationError):
            S.record_offer(self.user, self.lot("VN"), self.customer, 2)

    def test_escalation_after_no_action(self):
        self.receive(self.drug, [("E", 5, days(100))])
        S.run_expiry_scan(self.company)
        out = S.run_expiry_scan(self.company, today=TODAY() + timedelta(days=15))
        self.assertEqual(out["escalated"], 1)

    def test_trace_and_recall(self):
        self.receive(self.drug, [("RC", 10, days(300)), ("OTHER", 10, days(400))])
        self.deliver(self.drug, 3)
        pending = self.deliver(self.drug, 2, validate=False)
        t = S.trace(self.lot("RC"))
        self.assertEqual(len(t["receipts"]), 1)
        self.assertEqual(t["customers"][0][1]["delivered"], 3)
        recall = S.create_recall(self.users["qa"], self.company, self.drug, [self.lot("RC")],
                                 reason="Manufacturer notice")
        line = pending.moves.get().lines.get()
        self.assertEqual(line.lot.name, "OTHER")  # re-reserved away from the recalled lot
        S.quarantine_recalled_stock(self.users["qa"], recall)
        self.assertEqual(Quant.objects.get(lot__name="RC", quantity__gt=0).location,
                         self.wh.quarantine_location)


class ScreenTests(InventoryTestCase):
    def test_menu_pages_render_for_every_role(self):
        self.receive(self.drug, [("X", 5, days(300))])
        self.assert_nav_pages_render(["inventory"])

    def test_detail_pages_render(self):
        p = self.receive(self.drug, [("X", 5, days(300))])
        d = self.deliver(self.drug, 1)
        c = self.client_for("inventory")
        for url in [p.get_absolute_url(), d.get_absolute_url(), self.lot("X").get_absolute_url(),
                    f"/inventory/transfers/{d.pk}/pdf/", "/inventory/stock/?export=xlsx",
                    "/inventory/lots/?export=pdf", "/inventory/ageing/",
                    self.wh.get_absolute_url(), f"/inventory/products/{self.drug.pk}/"]:
            with self.subTest(url=url):
                self.assertEqual(c.get(url).status_code, 200)

    def test_receipt_flow_through_screens(self):
        c = self.client_for("warehouse")
        r = c.post("/inventory/transfers/new/receipt/", {
            "warehouse": self.wh.pk, "partner": self.vendor.pk, "scheduled_date": TODAY(),
            "origin": "", "note": "", "m-TOTAL_FORMS": 1, "m-INITIAL_FORMS": 0,
            "m-MIN_NUM_FORMS": 1, "m-MAX_NUM_FORMS": 1000,
            "m-0-product": self.drug.pk, "m-0-quantity": 5})
        self.assertEqual(r.status_code, 302)
        picking = Picking.objects.get(kind=Picking.RECEIPT)
        self.assertEqual(picking.moves.get().quantity, 5)

    def test_other_company_records_are_hidden(self):
        from core.testing import make_company
        other = make_company("Other Co")
        wh = S.create_warehouse(other, "Other", "OT")
        self.assertEqual(self.client_for("inventory").get(wh.get_absolute_url()).status_code,
                         404)


class ScreenActionTests(InventoryTestCase):
    def test_qa_scrap_and_count_through_screens(self):
        self.receive(self.drug, [("W1", 10, days(300))], release=False)
        qc = QualityCheck.objects.get()
        r = self.client_for("qa").post(qc.get_absolute_url(), {
            "approved_qty": 10, "rejected_qty": 0, "storage_ok": "on", "documents_ok": "on",
            "notes": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(S.available_to_sell(self.company, self.drug), 10)

        r = self.client_for("inventory").post("/inventory/scraps/new/", {
            "product": self.drug.pk, "lot": self.lot("W1").pk,
            "location": self.wh.stock_location.pk, "quantity": 2, "reason": self.reason.pk,
            "disposal_method": Scrap.DESTRUCTION, "notes": ""})
        self.assertEqual(r.status_code, 302)
        scrap = Scrap.objects.get()
        for role in ("gm", "qa"):
            self.client_for(role).post(scrap.get_absolute_url(), {"action": "approve"})
        scrap.refresh_from_db()
        self.assertEqual(scrap.state, Scrap.APPROVED)

        count = S.schedule_count(self.user, self.company, warehouse=self.wh,
                                 assigned_to=self.users["warehouse"])
        line = count.lines.get()
        r = self.client_for("warehouse").post(count.get_absolute_url(), {
            f"c-{line.pk}": "8", "x-TOTAL_FORMS": 0, "x-INITIAL_FORMS": 0,
            "x-MIN_NUM_FORMS": 0, "x-MAX_NUM_FORMS": 1000})
        self.assertEqual(r.status_code, 302)
        count.refresh_from_db()
        self.assertEqual(count.state, StockCount.CLOSED)

    def test_delivery_actions_and_recall_screen(self):
        self.receive(self.vaccine, [("VX", 10, days(300))])
        d = self.deliver(self.vaccine, 3, validate=False)
        c = self.client_for("warehouse")
        c.post(f"/inventory/transfers/{d.pk}/action/", {"action": "cold_chain"})
        c.post(f"/inventory/transfers/{d.pk}/action/", {"action": "validate"})
        d.refresh_from_db()
        self.assertEqual(d.state, Picking.DONE)
        qa = self.client_for("qa")
        r = qa.post(f"/inventory/recalls/new/?product={self.vaccine.pk}", {
            "product": self.vaccine.pk, "lots": [self.lot("VX").pk], "source": "authority",
            "authority_ref": "REF-1", "reason": "Potency issue"})
        self.assertEqual(r.status_code, 302)
        recall_url = r["Location"]
        html = qa.get(recall_url).content.decode()
        self.assertIn("Farm", html)
        self.assertEqual(qa.get(recall_url + "?export=xlsx").status_code, 200)
        qa.post(recall_url, {"action": "quarantine"})
        self.assertEqual(Quant.objects.get(lot__name="VX", quantity__gt=0).location,
                         self.wh.cold_quarantine_location)
