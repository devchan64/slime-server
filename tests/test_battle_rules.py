from copy import deepcopy
from unittest import TestCase

from app.battle_damage import initialize_damage_random, roll_attack_damage
from slime_core.battle_footprint import battle_blocked_anchors, battle_unit_cells


class BattleRules(TestCase):
    def test_replay(self):
        battle = {}
        self.assertEqual(roll_attack_damage(battle, 4), 4)
        initialize_damage_random(battle)
        saved = deepcopy(battle)
        hits = [roll_attack_damage(battle, 4) for _ in range(8)]
        self.assertEqual(hits, [roll_attack_damage(saved, 4) for _ in range(8)])
        self.assertEqual(battle["damageRandom"]["counter"], 8)
        self.assertTrue(all(1 <= hit <= 4 for hit in hits))

    def test_footprint(self):
        field = dict(columns=4, rows=4)
        giant = dict(id="large", sizeClass="large", position=dict(column=3, row=3), hp=1)
        hero = dict(id="hero", hp=1)
        battle = dict(blocked=[], units=[hero, giant])
        self.assertEqual(len(battle_unit_cells(giant, giant["position"], field)), 4)
        self.assertEqual(len(battle_blocked_anchors(battle, hero, field)), 4)
        giant["hp"] = 0
        self.assertEqual(battle_blocked_anchors(battle, hero, field), [])
