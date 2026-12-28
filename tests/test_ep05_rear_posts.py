"""EP05 후방 인계 지점에서 전투 안내와 실제 출전자가 일치해야 한다."""
from copy import deepcopy
from unittest import TestCase

from app import story_companions as party


def open_battle(scene):
    def cell(column):
        return dict(column=column, row=0)

    return dict(storySceneId=scene, status="ACTIVE", index=0,
                units=[dict(id="hero", side="ally", position=cell(0), hp=55),
                       dict(id="opponent", side="enemy", position=cell(7), hp=60)],
                battlefield=dict(columns=8, rows=1, allySpawns=[cell(1), cell(2), cell(4)]))


class RearPostTests(TestCase):
    def test_preview_spawn_retry_and_reconnect(self):
        # 279와 340은 전투 뒤에 잔류를 시작한다. 285와 331은 재합류 후 첫 전투다.
        for number, expected in (
            (279, ["raon", "mire"]),
            (281, ["mire"]),
            (282, ["mire"]),
            (285, ["raon", "mire", "seon"]),
            (324, ["raon", "mire", "seon"]),
            (328, ["mire", "seon"]),
            (331, ["raon", "mire", "seon"]),
            (340, ["raon", "mire", "seon"]),
            (341, ["mire", "seon"]),
        ):
            scene = f"CS-GARAM-SC{number:04d}"
            step_id = "fight" if number == 341 else "guard"
            with self.subTest(scene=scene):
                self.assertEqual([item["id"] for item in party.party_summary(scene, step_id)], expected)
                for _ in range(2):
                    battle = open_battle(scene)
                    battle["storyStepId"] = step_id
                    party.restore_party(battle, creating=True, story_power=235)
                    self.assertEqual([unit["storyCompanion"] for unit in battle["units"][2:]], expected)
                    battle["units"][2]["hp"] = 0
                    battle["index"] = 1
                    saved = deepcopy(battle)
                    self.assertEqual(party.projected_battle(battle), saved)
                    party.restore_party(battle)
                    self.assertEqual(battle, saved)

    def test_existing_battle_preserves_pre_patch_unit_and_turn(self):
        battle = open_battle("CS-GARAM-SC0341")
        defender = party.companion_unit("raon", dict(column=1, row=0), "defender", level=4)
        battle["units"].append(defender)
        battle.update(index=2, storyPartyResolved=True)
        saved = deepcopy(battle)
        party.restore_party(battle)
        self.assertEqual(battle, saved)
