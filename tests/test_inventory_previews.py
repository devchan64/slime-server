from unittest import TestCase
from unittest.mock import patch

from app.application import inventory_queries
from app import postgres_game_tactics as tactics
from app.postgres_game_inventory import bag, consume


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
