from unittest import TestCase
from app.domain.inheritance import compare
from app.application.season_equipment import capture


class InheritanceTests(TestCase):
    def preview(self, weights, selected=None, **changes):
        ids = [str(i) for i in range(len(weights))]
        equipment = [dict(id=iid, definition_snapshot=dict(weightG=weight), origin_contract_id=iid,
                          definition_id="sword", definition_version=1, reservation_id=None,
                          current_durability=1, max_durability=60) | changes
                     for iid, weight in zip(ids, weights)]
        records = [dict(battle_id="fight", completed_at=1, needs_review=False,
                        used_items=[dict(instanceId=iid,definitionId="sword") for iid in ids])]
        return compare(equipment,records,{"sword":dict(version=1)},ids if selected is None else selected)

    def test_independent_counts_and_grams(self):
        for weights, grams, items in (([1400,1200,400],0,0),([1400,1200,401],1,0),
                                      ([900,900,900,200],0,1),([800]*4,200,1)):
            result = self.preview(weights)
            self.assertEqual((result["excessWeightG"],result["excessItems"]), (grams,items))

    def test_invalid_or_held_items(self):
        for weight in (None,True,0,-1,2.5):
            with self.assertRaises(ValueError):
                self.preview([weight])
            self.assertEqual(self.preview([weight],[])["candidates"][0]["status"], "review")
        for changes in (dict(reservation_id="repair"), dict(definition_version=2),
                        dict(origin_contract_id="starter-body:hero"), dict(definition_snapshot=dict(parts=["x"]))):
            with self.assertRaises(ValueError):
                self.preview([100],**changes)
        with self.assertRaises(ValueError):
            self.preview([100],["0","0"])

    def test_capture_keeps_first_version_and_flags_missing_identity(self):
        battle = {}
        item = dict(instanceId="s",definitionId="sword",stateVersion=2)
        hero = dict(equipment=dict(slots=dict(main_hand=item)))
        capture(battle,"owner",hero)
        item["stateVersion"] = 3
        capture(battle,"owner",hero)
        self.assertEqual(battle["worldEquipmentActions"]["owner"]["items"]["s"]["stateVersion"],2)
        capture(battle,"other",{})
        self.assertTrue(battle["worldEquipmentActions"]["other"]["needsReview"])

    def test_review_requires_direct_action_and_matching_snapshot(self):
        from app.equipment_review_admin import verified_action
        gear = dict(owner_player_id="hero", definition_id="vest", definition_snapshot=dict(slot="body"),
                    state_version=3, created_at=10)
        item = dict(instanceId="a", definitionId="vest", slot="body", stateVersion=2)
        log = dict(needsReview=False, items={"a":item})
        battle = dict(id="fight", status="FINISHED", result="WIN", finishedAt=30,
                      lootResult={"hero":{}}, worldBattleActors=["hero"], worldEquipmentActions={"hero":log})

        def verify(record, owned=gear):
            return verified_action(record, "hero", "fight", 30, True, {"a":owned})

        self.assertEqual(verify(battle)["used_items"], [item])
        for change in (dict(status="ACTIVE"),dict(result="LOSE"),dict(finishedAt=31),dict(lootResult={}),
                       dict(worldBattleActors=["other"]),dict(worldEquipmentActions={}),
                       dict(worldEquipmentActions={"hero":dict(log, needsReview=True)})):
            with self.assertRaises(ValueError):
                verify(battle | change)
        for change in (dict(state_version=1),dict(owner_player_id="other"),dict(definition_id="other"),
                       dict(definition_snapshot=dict(slot="main_hand")),dict(created_at=31)):
            with self.assertRaises(ValueError):
                verify(battle,gear | change)

    def test_same_tool_used_in_battle_and_survey_has_one_latest_source(self):
        from app.domain.inheritance import usage_order
        gear = dict(id="lens", definition_snapshot=dict(weightG=180), origin_contract_id="craft",
                    definition_id="survey-lens",definition_version=2,reservation_id=None,
                    current_durability=17,max_durability=40)
        usage = dict(used_items=[dict(instanceId="lens",definitionId="survey-lens")],needs_review=False)
        battle = dict(usage,battle_id="fight",completed_at=2)
        survey = dict(usage,survey_id="task",completed_at=3)
        for records, expected, excluded in (([survey,battle],"surveyId","battleId"),
                                            ([survey,dict(battle,completed_at=4)],"battleId","surveyId")):
            result = compare([gear], sorted(records,key=usage_order), {"survey-lens":dict(version=2)}, ["lens"])
            candidate, = result["candidates"]
            self.assertIn(expected,candidate)
            self.assertNotIn(excluded,candidate)
            self.assertEqual(result["selectedWeightG"],180)
