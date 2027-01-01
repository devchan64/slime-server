from unittest import TestCase
from app.application.player_view import last_battle_result
from app.domain import world_drops as drops
from copy import deepcopy


class DissectionResult(TestCase):
    def setUp(self):
        self.player = {"id":"hero"}
        self.data = dict(playMode="WORLD_STORY",openWorldOnly=True,lastResultVersion=2,skills={"monster_dissection":1})
        self.result = dict(result="WIN",battleId="battle",materials=[],coins=0)
        self.battle = dict(participants=["hero"], units=[dict(id="hero",side="ally")], lootRolls=[dict(quantity=0,preservation="normal")])
        drops.freeze(self.battle,dict(skillId="monster_dissection"),[("hero","hero",self.data)])

    def test_snapshot_after_growth(self):
        before = deepcopy(self.result)
        self.data["lastResult"] = drops.solo_report(self.result,self.battle,"hero")
        self.data["skills"]["monster_dissection"] = 5
        for _ in range(2):
            saved = last_battle_result(None,self.player,self.data)
            self.assertEqual(saved["dissection"],dict(operatorId="hero",usableLevel=1))
            self.assertEqual(self.result,before)

    def test_knife_only_on_ordinary_finish(self):
        self.battle[drops.SNAPSHOT][drops.KNIFE_BONUS] = True
        self.battle[drops.ROLLS][0]["unitId"] = "enemy"
        for action, skill, applies in [("ATTACK", None, True), ("SKILL", "fire_bolt", False),
                                       ("ATTACK", "preserve_strike", False)]:
            self.battle[drops.FINISHES] = {"enemy": dict(action=action, actionId=skill)}
            self.data["lastResult"] = drops.solo_report(self.result, self.battle, "hero")
            report = last_battle_result(None, self.player, self.data)["dissection"]
            self.assertEqual(report["usableLevel"], 1)
            self.assertEqual(report.get("knifeBonus", False), applies)

    def test_no_inferred_level(self):
        snap = self.battle["dissectionSnapshot"]
        for changes in [dict(usable=False),dict(learned=False),dict(level=0),dict(operatorId="other"),
                        dict(dissectionSourceId="other"),dict(level=True),dict(level=3)]:
            battle = dict(self.battle,dissectionSnapshot={**snap,**changes})
            self.assertIs(drops.solo_report(self.result,battle,"hero"),self.result)
        for battle in [{},dict(self.battle,participants=["other","hero"])]:
            self.assertIs(drops.solo_report(self.result,battle,"hero"),self.result)

    def test_compatibility(self):
        saved = drops.solo_report(self.result,self.battle,"hero")
        for result in [self.result,dict(saved,result="LOSS"),dict(saved,dissection={"operatorId":"other","usableLevel":1})]:
            self.assertNotIn("dissection", last_battle_result(None,self.player,dict(self.data,lastResult=result)))
        self.assertNotIn("dissection",last_battle_result(None,self.player,dict(self.data,lastResult=saved,openWorldOnly=False)))

    def test_support_and_non_material_results(self):
        for patch in [dict(partyId="party"),dict(storySceneId="story"),dict(lootRolls=[]),
                      dict(lootRolls=[dict(quantity=0)]),dict(units=self.battle["units"]+[dict(id="loan:friend",side="ally")])]:
            self.assertIs(drops.solo_report(self.result,{**self.battle,**patch},"hero"),self.result)
