from copy import deepcopy
from unittest import TestCase

from app.domain import raw_stock
from app.rule_errors import RuleError
from app.stock import debit


class RawStockTests(TestCase):
    def test_world_credits_keep_old_origin_unknown(self):
        data = dict(openWorldOnly=True, materials=dict(hide=2))
        raw_stock.credit(data, "hide", 3, raw_stock.BATTLE, "fight")
        raw_stock.credit(data, "hide", 1, raw_stock.SUPPORT, "reward")
        rows = data["rawMaterialBatches"]["hide"]
        self.assertEqual([(r["source"], r["sourceId"], r["quantity"]) for r in rows],
                         [("legacy", None, 2), ("battle", "fight", 3), ("supportReward", "reward", 1)])
        self.assertEqual(len({r["batchId"] for r in rows}), 3)
        rows[0]["protected"] = True
        rows[1]["reservedQuantity"] = 1
        self.assertEqual(raw_stock.available(data, "hide"), 3)
        before = deepcopy(data)
        with self.assertRaises(RuleError):
            debit(data, "materials", "hide", 4)
        self.assertEqual(data, before)
        debit(data, "materials", "hide", 3)
        self.assertEqual(data["materials"], dict(hide=3))
        self.assertEqual(rows, [before["rawMaterialBatches"]["hide"][0],
                                dict(before["rawMaterialBatches"]["hide"][1], version=2, quantity=1)])

    def test_corrupt_counts_cannot_fall_back_to_unprotected_total(self):
        data = dict(openWorldOnly=True)
        raw_stock.credit(data, "hide", 2, raw_stock.SUBSTITUTE, "hunt")
        for changes in (dict(quantity=1), dict(protected=0), dict(reservedQuantity=3), dict(version=False)):
            broken = deepcopy(data)
            broken["rawMaterialBatches"]["hide"][0].update(changes)
            before = deepcopy(broken)
            with self.assertRaises(RuleError):
                debit(broken, "materials", "hide", 1)
            self.assertEqual(broken, before)

    def test_story_stock_and_refined_stock_remain_independent(self):
        data = dict(refinedMaterials=dict(hide=3))
        raw_stock.credit(data, "hide", 2, raw_stock.PARCEL, "gift")
        debit(data, "materials", "hide", 2)
        self.assertEqual(data, dict(materials={}, refinedMaterials=dict(hide=3)))

    def test_partial_unprotect_preserves_source_and_reservation(self):
        data = dict(openWorldOnly=True, materials=dict(hide=5))
        raw_stock.set_protection(data, "hide", "legacy", 1, 3, True)
        first, protected = data["rawMaterialBatches"]["hide"]
        self.assertEqual((first["quantity"], protected["quantity"]), (2,3))
        protected["reservedQuantity"] = 1
        before = deepcopy(data)
        with self.assertRaises(ValueError):
            raw_stock.set_protection(data, "hide", protected["batchId"], 1, 3, False)
        self.assertEqual(data, before)
        raw_stock.set_protection(data, "hide", protected["batchId"], 1, 2, False)
        self.assertEqual(raw_stock.available(data, "hide"), 4)
        self.assertEqual(protected["reservedQuantity"], 1)
        self.assertEqual(data["rawMaterialBatches"]["hide"][-1]["source"], "legacy")
        self.assertEqual(data["materials"]["hide"], 5)

    def test_explicit_sale_never_fills_from_other_batches(self):
        data = dict(openWorldOnly=True)
        raw_stock.credit(data, "hide", 4, raw_stock.BATTLE, "fight")
        raw_stock.credit(data, "hide", 2, raw_stock.PARCEL, "gift")
        first, second = data["rawMaterialBatches"]["hide"]
        selection = dict(batch_id=second["batchId"], version=1, source="parcel")
        before = deepcopy(data)
        with self.assertRaises(ValueError):
            raw_stock.consume_selected(data, "hide", 3, **selection)
        self.assertEqual(data, before)
        raw_stock.consume_selected(data, "hide", 1, **selection)
        self.assertEqual((first["quantity"], second["quantity"], data["materials"]["hide"]), (4,1,5))
        with self.assertRaises(ValueError):
            raw_stock.consume_selected(data, "hide", 1, **selection)

    def test_automatic_sale_keeps_previous_receipt_input(self):
        from app.postgres_game_items import Sale
        sale = Sale(requestId="11111111-1111-4111-8111-111111111111", expectedVersion=0,
                    materialId="hide", quantity=1, unitPriceP=1, policyVersion=1)
        self.assertNotIn("rawBatch", sale.model_dump_json())

    def test_substitute_preservation_uses_effective_level_and_survives_split(self):
        from app.postgres_game_hunting import dissection_level
        policy = dict(skillId="monster_dissection")
        for level, locked, expected in ((None,False,"damaged"),(0,False,"damaged"),(1,False,"normal"),
                                        (3,False,"normal"),(4,False,"intact"),(6,True,"damaged")):
            with self.subTest(level=level, locked=locked):
                data = dict(openWorldOnly=True, skills={} if level is None else dict(monster_dissection=level),
                            skillUseLocks=dict(monster_dissection=locked))
                effective = dissection_level(data, policy)
                raw_stock.credit(data, "hide", 2, raw_stock.SUBSTITUTE, "hunt",
                                 preservation=raw_stock.ordinary_preservation(effective))
                row, = raw_stock.batches(data, "hide")
                raw_stock.set_protection(data, "hide", row["batchId"], 1, 1, True)
                self.assertEqual([(r["source"], r["preservation"]) for r in raw_stock.batches(data, "hide")],
                                 [("substituteHunt", expected)] * 2)
                self.assertEqual(data["skills"].get("monster_dissection"), level)
