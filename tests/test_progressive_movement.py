import json
from unittest import TestCase

from app.postgres_game_movement import initialize_movement, move, preview
from app.postgres_game_tactics import recover_ap
from app.postgres_game_battle_view import player_tactics
from app.postgres_game_combat import player_auto_step


def cell(column):
    return dict(column=column, row=0)


class ProgressiveMovementTests(TestCase):
    def setUp(self):
        board = dict(columns=11, rows=1, blocked=[], elevations=[[0]*11], tiles=[["grass"]*11],
                     apCosts=dict(grass=dict(baseCost=1, extraCost=0, extraChanceBasisPoints=0)))
        self.hero = dict(id="hero", side="ally", position=cell(0), hp=8, maxHp=10,
                         ap=18, maxAp=18, attack=4, defense=1, range=[1, 1])
        enemy = dict(id="enemy", side="enemy", position=cell(10), hp=10, maxHp=10,
                     attack=3, defense=1, range=[1, 1], appearance="slime")
        self.battle = dict(status="ACTIVE", participants=["hero"], turnId=1,
                           units=[self.hero, enemy], battlefield=board)
        initialize_movement(self.battle)

    def test_split_and_resume(self):
        move(self.battle, self.hero, cell(4))
        battle = json.loads(json.dumps(self.battle))
        hero = battle["units"][0]
        tactics = player_tactics(battle, hero, None, preview(battle, hero))
        self.assertEqual((tactics["movedSteps"], tactics["nextMoveExtra"]), (4, 1))
        options = {m["position"]["column"]: m for m in tactics["moves"]}
        self.assertNotIn(9, options)
        self.assertEqual(options[8]["apCost"], 10)
        self.assertEqual(options[5]["apReserve"], "both")
        move(battle, hero, cell(8))
        self.assertEqual(hero["ap"], 4)
        recover_ap(hero, battle)
        self.assertNotIn("movedSteps", hero)

    def test_interrupted(self):
        move(self.battle, self.hero, cell(8), after_step=lambda b, actor: actor["position"] == cell(3))
        self.assertEqual((self.hero["ap"], self.hero["movedSteps"]), (15, 3))

    def test_old_save(self):
        del self.battle["battlefield"]["movementApPolicy"]
        move(self.battle, self.hero, cell(9))
        self.assertEqual(self.hero["ap"], 9)
        self.assertNotIn("movedSteps", self.hero)

    def test_auto_stops_before_unaffordable_step(self):
        for column in range(1, 9):
            action = player_auto_step(self.battle)
            self.assertEqual(action["position"], cell(column))
            move(self.battle, self.hero, action["position"])
        self.assertEqual(player_auto_step(self.battle)["type"], "END_TURN")
