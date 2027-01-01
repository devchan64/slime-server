"""공방에서 수량과 비율을 적용하는 순서를 고정한다."""

from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_production as production, workshop_quotes as workshop


class WorkshopPricingTests(TestCase):
    def test_minimum_and_rounding_apply_per_item_in_both_workshops(self):
        policy = dict(minimumFeeP=2, feePercentOfReferencePrice=25, itemIds=["item"])
        for value, expected in [(1, 6), (9, 9)]:
            spec = dict(valueP=value, craftSeconds=4, name="item", stackLimit=5, recipe=[])
            items = dict(consumablePolicy=policy, consumables=dict(item=spec))
            with patch.object(workshop, "catalog", return_value=items):
                quote, _ = workshop.quote(None, "p", "consumable", "item", 3)
                self.assertEqual(quote["costP"], expected)

            policies = {"material-recipes": dict(policy=policy)}
            with (
                patch.object(production, "policies", return_value=policies),
                patch.object(production, "recipes", return_value=dict(item=spec)),
                patch.object(production, "select", return_value=dict(requiredMaterials=[])),
                patch.object(production, "price"),
            ):
                quote, _ = production.quote(None, dict(id="p", data={}), "city", "material", "item", 3)
                self.assertEqual(quote["costP"], expected)

    def test_missing_materials_round_once_after_allocation(self):
        policies = {
            "guild-material-prices": dict(version=1, prices=dict(a=1)),
            "refined-material-prices": dict(version=2, prices=dict(b=1)),
            "crafting-material-substitution": dict(numerator=3, denominator=2),
        }
        parts = [dict(materialId="a", quantity=2), dict(materialId="b", quantity=1)]
        quote = dict(costP=7, requiredMaterials=parts)
        with patch.object(production, "policies", return_value=policies), patch.object(
            production, "catalog", return_value=dict(refinedMaterials=dict(b={}))
        ):
            production.price(quote, dict(materials=dict(a=1)))
        self.assertEqual(quote["missingMaterialCostP"], 3)
        self.assertEqual(quote["costP"], 10)

    def test_repair_uses_loss_before_reducing_maximum_durability(self):
        policy = dict(maximumLoss=1, minimumMaximumBeforeRepair=5, missingPointsPerP=4,
                      minimumCostP=2, durationSeconds=60)
        row = dict(max_durability=20, equipped_slot=None, reservation_id=None, state_version=1)
        with patch.object(workshop, "catalog", return_value=dict(repair=policy)):
            for missing, expected in [(2, 2), (8, 2), (9, 3)]:
                with patch.object(workshop, "owned", return_value=dict(row, current_durability=20 - missing)):
                    quote, _ = workshop.quote(None, "p", "repair", "gear")
                    self.assertEqual((quote["costP"], quote["after"]), (expected, 19))


class RepairHistoryTests(TestCase):
    def test_repair_name_uses_owned_snapshot_without_changing_saved_quote(self):
        from unittest.mock import Mock
        from app.postgres_game_city import page
        quote = dict(format=workshop.CITY_FORMAT, kind="repair", after=19)
        row = dict(id="contract", facility_id="shop", quote=quote, instance_id="gear",
                   started_at=1, ready_at=2, claimed_at=3)
        gear = dict(id="gear", definition_snapshot=dict(name="스태프", englishName="Staff"))
        db = Mock()
        db.execute.return_value.fetchall.side_effect = [[row], [gear], [row], []]
        for expected in ["Staff", None]:
            result = page(db, dict(id="hero", data=dict(version=1)), "shop", "repair", None, 4)
            public = result["entries"][0]["quote"]
            self.assertEqual(public.get("definitionSnapshot", {}).get("englishName"), expected)
            self.assertNotIn("definitionSnapshot", quote)
