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
