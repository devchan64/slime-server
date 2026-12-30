from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app.application.item_operations import first_lesson
from app.rule_errors import RuleError


class FirstLessonTests(TestCase):
    def setUp(self):
        self.series = dict(serviceStatus="OPEN", worldId="sample", worldSeasonId="first")
        self.data = dict(openWorldOnly=True, playMode="WORLD_STORY", worldId="sample", worldSeasonId="first",
                         skills={}, skillGrowthBaselines={}, sp=5, coins=0, fp=0)
        self.player = dict(data=self.data, channel="ow:sample:first:iseulon")
        policy = patch("app.costume_policy.policy", return_value=(self.series, {}))
        policy.start()
        self.addCleanup(policy.stop)

    def test_free_even_without_cards_or_citizenship_and_never_resets_growth(self):
        receipt = first_lesson(self.player, "iseulon-bookshop")
        self.assertEqual(receipt, dict(learned=True, skillId="literacy", level=0))
        self.assertEqual(self.data["skillGrowthBaselines"], {"literacy": 0})
        self.assertEqual((self.data["sp"], self.data["fp"], self.data["coins"]), (5, 0, 0))
        self.data["skills"]["literacy"] = 2
        before = deepcopy(self.player)
        self.assertFalse(first_lesson(self.player, "iseulon-bookshop")["learned"])
        self.assertEqual(self.player, before)

    def test_other_facility_mode_season_and_preparing_reject(self):
        with self.assertRaises(RuleError):
            first_lesson(self.player, "other")
        for changes in (dict(openWorldOnly=False), dict(worldSeasonId="previous")):
            with self.assertRaises(RuleError):
                first_lesson(dict(self.player, data=self.data | changes), "iseulon-bookshop")
        self.series["serviceStatus"] = "PREPARING"
        with self.assertRaises(RuleError):
            first_lesson(self.player, "iseulon-bookshop")
        self.assertEqual(self.data["skills"], {})

    def test_literacy_two_then_scouting_one_costs_four_sp_and_one_card(self):
        from types import SimpleNamespace
        from app.postgres_game_progression import grow_skill
        from app.postgres_game_economy import card_command

        self.data.update(name="sample", mode="FIELD", cp=5, cpGeneral=0, cpSeasonal=5,
                         attributes=dict(body=1, intellect=1, spirit=1))
        first_lesson(self.player, "iseulon-bookshop")
        grow_skill(self.data, "literacy")
        grow_skill(self.data, "literacy")
        self.assertEqual(self.data["sp"], 2)
        self.data["skillCards"] = {"sample": dict(definitionSnapshot=dict(grantsSkill="scouting", literacyRequired=2))}
        card_command(None, self.player, SimpleNamespace(requestId="use"), "sample", None, 100)
        grow_skill(self.data, "scouting")
        self.assertEqual(self.data["skills"], dict(literacy=2, scouting=1))
        self.assertEqual(self.data["sp"], 1)
        self.assertEqual(self.data["skillCards"], {})
