"""기록실에서 기다리는 동료의 슬롯은 유지하되 측면에 중복 배치하지 않는다."""
from unittest import TestCase
from app import story_companions as party


class SidePartyTests(TestCase):
    def test_record_room_and_rejoin(self):
        scene = "CS-GARAM-SC0246"
        full = ["raon", "mire", "tessa"]
        self.assertEqual(party.encounter_party(scene), full)
        self.assertEqual(party.active_companions(scene, "guard"), full)
        self.assertEqual([m["id"] for m in party.party_summary(scene, "side")], ["raon", "tessa"])
        self.assertEqual(party.active_companions(scene, None), full)
        self.assertEqual(party.active_companions("CS-GARAM-SC0247", "guard"), full)
        self.assertEqual(party.encounter_party(scene), full)

    def test_deploy_once_without_reserve_replacement(self):
        def cell(column):
            return dict(column=column, row=0)

        board = dict(columns=8, rows=1, allySpawns=[cell(4), cell(2), cell(1)])
        units = [dict(id="hero", side="ally", position=cell(0), hp=10),
                 dict(id="opponent", side="enemy", position=cell(7), hp=10)]
        battle = dict(storySceneId="CS-GARAM-SC0246", storyStepId="side", status="ACTIVE",
                      units=units, battlefield=board)
        party.restore_party(battle, creating=True, story_power=219)
        self.assertEqual([unit["storyCompanion"] for unit in units[2:]], ["raon", "tessa"])
        units[2]["hp"] = 1
        party.restore_party(battle)
        self.assertEqual(len(units), 4)
        self.assertEqual(units[2]["hp"], 1)

    def test_rear_guard_keeps_slot_without_deploying(self):
        for number, step in [(281, "guard"), (282, "guard"), (328, "guard"), (341, "fight")]:
            scene = f"CS-GARAM-SC{number:04}"
            with self.subTest(scene=scene):
                full = party.encounter_party(scene)
                self.assertIn("raon", full)
                self.assertEqual(party.active_companions(scene, None), full)
                self.assertEqual(party.active_companions(scene, step),
                                 [key for key in full if key != "raon"])
