from unittest import TestCase
from unittest.mock import patch

from app import order_commands as orders, postgres_game_workshop as workshop
from app.application.item_operations import check_workshop_access
from app.rule_errors import RuleError


class WorldWorkshop(TestCase):
    def setUp(self):
        series = dict(serviceStatus="OPEN", worldId="sample", worldSeasonId="first")
        self.policy = patch("app.costume_policy.policy", return_value=(series, {}))
        self.policy.start()
        self.addCleanup(self.policy.stop)
        self.record = dict(playerId="hero", cityId="town", startsAt=10, expiresAt=20, source="purchase")
        self.player = dict(id="hero", channel="ow:sample:first:town",
                           data=dict(openWorldOnly=True, playMode="WORLD_STORY", worldId="sample",
                                     worldSeasonId="first", citizenships=[self.record]))

    def test_new_contract_requires_local_owner_at_acceptance(self):
        for operation in (workshop.CITY_ORDER, workshop.REFINE):
            check_workshop_access(self.player, operation, "town", 10)
            for city, now in (("town", 9), ("town", 20), ("other", 15), (None, 15)):
                with self.subTest(operation=operation, city=city, now=now), self.assertRaises(RuleError):
                    check_workshop_access(self.player, operation, city, now)
        self.record["playerId"] = "other"
        with self.assertRaises(RuleError):
            check_workshop_access(self.player, workshop.CITY_ORDER, "town", 15)

    def test_expiry_preserves_claims_and_sale_but_no_remote_access(self):
        for operation in (orders.CITY_CLAIM, orders.CLAIM_REFINED, orders.MATERIAL_SALE):
            check_workshop_access(self.player, operation, "town", 20)
        for operation in (workshop.ORDER, workshop.REFINE, orders.CLAIM, orders.CLAIM_REFINED):
            with self.assertRaises(RuleError):
                check_workshop_access(self.player, operation, None, 15)
            check_workshop_access(dict(data={}), operation, None, 15)

    def test_wrong_season_denied_even_with_citizenship(self):
        self.player["channel"] = "ow:sample:other:town"
        with self.assertRaises(RuleError):
            check_workshop_access(self.player, workshop.CITY_ORDER, "town", 15)

    def test_water_counter_requires_current_world_and_price(self):
        from types import SimpleNamespace
        from app import workshop_water
        from app.domain import raw_stock

        data = self.player["data"]
        data.update(version=1, coins=4)
        facility = workshop_water.WATER_COUNTER_ID
        self.assertIsNone(workshop_water.water_offer(self.player, "another-workshop"))
        self.assertIsNone(workshop_water.water_offer(dict(data={}), facility))
        body = SimpleNamespace(quantity=2, requestId="sample", unitPriceP=1, policyVersion=1)
        with self.assertRaises(RuleError):
            workshop_water.purchase_water(self.player, facility, body)
        self.assertEqual(data["coins"], 4)
        body.unitPriceP = workshop_water.WATER_UNIT_PRICE
        data["coins"] = 3
        with self.assertRaises(RuleError):
            workshop_water.purchase_water(self.player, facility, body)
        self.assertEqual(raw_stock.available(data, "clean-water"), 0)
        data["coins"] = 4
        receipt = workshop_water.purchase_water(self.player, facility, body)
        self.assertEqual((receipt["costP"], data["coins"], raw_stock.available(data, "clean-water")), (4, 0, 2))

    def test_water_requires_available_stock_before_charging(self):
        from app import postgres_game_production as production
        from app.domain import raw_stock

        data = self.player["data"]
        water = "clean-water"
        rules = {
            "guild-material-prices": dict(version=1, prices={water: 1}),
            "refined-material-prices": dict(version=1, prices={"other": 1}),
            "crafting-material-substitution": dict(numerator=3, denominator=2),
        }
        parts = [dict(materialId=water, quantity=2), dict(materialId="other", quantity=1)]
        quote = dict(kind="consumable", costP=1, requiredMaterials=parts)
        with patch.object(production, "policies", return_value=rules), patch.object(
            production, "catalog", return_value=dict(refinedMaterials={"other": {}})
        ):
            raw_stock.credit(data, water, 2, "legacy", None)
            batch = data["rawMaterialBatches"][water][0]
            for protected, reserved in [(True, 0), (False, 1)]:
                batch.update(protected=protected, reservedQuantity=reserved)
                with self.assertRaises(RuleError) as failure:
                    production.price(quote, data)
                self.assertEqual(failure.exception.code, "INSUFFICIENT_ITEMS")
                self.assertEqual(data["materials"][water], 2)
            batch.update(reservedQuantity=0)
            production.price(quote, data)
            self.assertEqual(quote["costP"], 3)
            production.consume(data, quote)
            self.assertEqual(raw_stock.available(data, water), 0)
