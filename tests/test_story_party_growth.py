"""저장 중인 전투와 새 스토리 전투의 동료 생성 경계를 검증한다."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app import story_companions as party


class StoryPartyGrowthTests(TestCase):
    def test_power_tiers_and_roles(self):
        self.assertEqual([party.growth_level(p) for p in (0, 164, 165, 189, 190, 265, 999)], [0, 0, 1, 1, 2, 5, 5])
        defender = party.companion_unit("raon", {}, "defender", level=5)
        attacker = party.companion_unit("mire", {}, "attacker", level=5)
        self.assertGreater(defender["defense"], attacker["defense"])
        self.assertGreater(attacker["attack"], defender["attack"])
        self.assertGreater(attacker["maxAp"], defender["maxAp"])
        self.assertEqual(attacker["ap"], attacker["maxAp"])

    @patch.object(party, "encounter_party", return_value=["raon", "mire"])
    def test_new_formation_and_saved_party(self, _members):
        def cell(column):
            return dict(column=column, row=0)

        board = dict(columns=8, rows=1, allySpawns=[cell(4), cell(2), cell(1)])
        units = [dict(id="hero", side="ally", position=cell(0), hp=10),
                 dict(id="opponent", side="enemy", position=cell(7), hp=10)]
        battle = dict(storySceneId="CS-GARAM-SC0399", status="ACTIVE", units=units, battlefield=board)
        legacy = deepcopy(battle)
        early = deepcopy(battle)
        party.restore_party(early, creating=True, story_power=140)
        self.assertEqual([(u["position"], u["ap"]) for u in early["units"][2:]], [(cell(1), 8), (cell(4), 8)])
        party.restore_party(battle, creating=True, story_power=269)
        self.assertEqual([unit["position"] for unit in units[2:]], [cell(1), cell(4)])
        units[2].update(hp=1, ap=0)
        saved = deepcopy(battle)
        party.restore_party(battle, creating=True, story_power=200)
        self.assertEqual(battle, saved)
        party.restore_party(legacy)
        self.assertEqual(legacy["units"][2]["hp"], 10)
        self.assertEqual(legacy["units"][3]["maxAp"], 6)
