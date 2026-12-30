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
