from unittest import TestCase
from unittest.mock import Mock, patch

from app.application import inventory_queries
from app import postgres_game_tactics as tactics
from app.postgres_game_inventory import bag, consume, summarize_bag_weight


class InventoryPreviewTests(TestCase):
    def test_replacement_and_removal_match_battle_without_mutating_slots(self):
        rules = dict(actionPoints=dict(weightGramsPerAp=500, minimumEffectiveAp=1), actions={})
        data = dict(attributes=dict(body=1))
        old = dict(instanceId="old", weightG=300, equippedSlot="main_hand")
        slots = dict(main_hand=old, body=dict(instanceId="vest", weightG=200))
        new = dict(instanceId="new", slot="main_hand", equippedSlot=None, weightG=1800)
        with patch.object(inventory_queries, "catalog", return_value=rules):
            previews = inventory_queries.loadout_previews(data, slots, [new, old])
        self.assertIs(slots["main_hand"], old)
        self.assertEqual(set(previews["equipActionPoints"]), {"new"})
        for summary, expected_slots, weight in [
            (previews["actionPoints"], slots, 500),
            (previews["equipActionPoints"]["new"], dict(slots, main_hand=new), 2000),
            (previews["unequipActionPoints"]["main_hand"], dict(body=slots["body"]), 200),
        ]:
            unit = dict(equipment=dict(slots=expected_slots))
            with patch.object(tactics, "catalog", return_value=rules):
                tactics.capture_tactics(unit, data)
            self.assertEqual(summary["totalWeightG"], weight)
            self.assertEqual(summary["effectiveMaxAp"], unit["maxAp"])

    def test_world_attack_weight_boundaries_and_equipment_changes(self):
        rules = dict(actionPoints=dict(weightGramsPerAp=10000, basicAttackApCost=3))
        for units, weight, reduction in ((400, 9999, 0), (400, 10000, 1), (400, 20000, 10001),
                                         (401, 10000, 1), (499, 19899, 9900), (550, 19999, 0),
                                         (450, 14999, 5000), (399, 10000, None), (300, 0, None)):
            data = dict(openWorldOnly=True, playMode="WORLD_STORY", attributePrecisionPolicyVersion=2,
                        attributes=dict(body=units // 100 - 2, spirit=1, intellect=1),
                        attributeFractionHundredths=dict(body=units % 100, spirit=0, intellect=0))
            slots = dict(body=dict(instanceId="coat", weightG=weight))
            item = dict(instanceId="light", slot="body", equippedSlot=None, weightG=0)
            with patch.object(inventory_queries, "catalog", return_value=rules):
                previews = inventory_queries.loadout_previews(data, slots, [item])
            budget = previews["actionPoints"]["worldAttackBudget"]
            self.assertEqual(budget["baseHundredths"], units)
            self.assertEqual(budget["effectiveHundredths"], max(0, units - weight // 10000 * 100))
            self.assertEqual(budget["preserve"].get("reduceWeightG"), reduction)
            self.assertEqual(budget["preserve"]["missingBaseHundredths"], max(0, 400 - units))
            if reduction is None:
                self.assertNotIn("maximumWeightG", budget["preserve"])
            if units == 399:
                self.assertEqual(budget["basic"]["reduceWeightG"], 1)
            for alternative in (previews["unequipActionPoints"]["body"], previews["equipActionPoints"]["light"]):
                self.assertEqual(alternative["worldAttackBudget"]["effectiveHundredths"], units)
            data.pop("openWorldOnly")
            self.assertNotIn("worldAttackBudget", tactics.equipment_ap_summary(data, slots, rules))

    def test_level_batches_count_weight_by_quantity_and_consume_only_selected_batch(self):
        batches = [
            dict(batchId=str(level), quantity=level, productionResult=dict(
                productId="lamp", usage="consumable", itemLevel=level, performanceVersion=1,
                performance=dict(effect_duration_seconds=level * 60)))
            for level in (1, 2)
        ]
        data = dict(attributes=dict(body=1), productionBatches=batches, position=dict(x=0, y=0))
        spec = dict(name="등불", englishName="Lamp", weightG=150, effect="place_light_marker")
        with patch("app.production_catalog.recipes", return_value={"lamp": spec}):
            before = bag(data)
            self.assertEqual([row["itemLevel"] for row in before["items"]], [1, 2])
            self.assertEqual(before["knownWeightG"], 450)
            consume(data, "production-batch:2", "field", 10, "request")
            self.assertEqual(data["personalMarkers"][0]["expiresAt"], 130)
            self.assertEqual([row["quantity"] for row in batches], [1, 1])
            self.assertEqual(bag(data)["knownWeightG"], 300)
            consume(data, "production-batch:2", "field", 11, "next")
            self.assertEqual([row["batchId"] for row in batches], ["1"])


class EquipmentPageTests(TestCase):
    def test_lookahead_is_not_displayed_or_used_for_previews(self):
        for count, expected_cursor in ((0, None), (50, None), (51, "item-49")):
            with self.subTest(count=count):
                rows = [dict(id=f"item-{index}") for index in range(count)]
                page, weight, db = Mock(), Mock(), Mock()
                page.fetchall.return_value = rows
                weight.fetchone.return_value = dict(total=900)
                worn = dict(id="other-page", equipped_slot="body")
                db.execute.side_effect = [page, [worn], weight]
                player = dict(id=7, data=dict(version=4))
                with (
                    patch.object(inventory_queries, "lock_roster", return_value=(None, player, None)),
                    patch.object(inventory_queries, "database_time", return_value=10),
                    patch("app.runtime_fields.runtime_fields", return_value={}),
                    patch.object(inventory_queries, "permit_summary", return_value=dict(records=[{}])),
                    patch.object(inventory_queries, "bag", return_value=dict(knownWeightG=100, unknownWeightQuantity=0)),
                    patch.object(inventory_queries, "display", side_effect=lambda row: row) as display,
                    patch.object(inventory_queries, "loadout_previews", return_value={}) as previews,
                ):
                    result = inventory_queries.equipment(db, "token", None, False)
                self.assertIn("LIMIT 51", db.execute.call_args_list[0].args[0])
                self.assertEqual(result["nextCursor"], expected_cursor)
                self.assertEqual(result["items"], rows[:50])
                self.assertEqual(display.call_count, min(count, 50) + 1)
                previews.assert_called_once_with(player["data"], {"body": worn}, rows[:50])
                self.assertEqual(result["bag"], dict(knownWeightG=1000, unknownWeightQuantity=1))


class BagWeightTests(TestCase):
    def test_player_and_equipment_views_can_reuse_the_same_summary(self):
        summary = dict(knownWeightG=400, unknownWeightQuantity=3, capacityG=20000)
        permits = dict(records=[{}, {}])
        player_view = summarize_bag_weight(summary, permits)
        equipment_view = summarize_bag_weight(summary, permits, equipment_grams=600)
        self.assertEqual(player_view, dict(knownWeightG=400, unknownWeightQuantity=5, capacityG=20000))
        self.assertEqual(equipment_view, dict(knownWeightG=1000, unknownWeightQuantity=5, capacityG=20000))
        self.assertEqual(summary, dict(knownWeightG=400, unknownWeightQuantity=3, capacityG=20000))
