import unittest
from copy import deepcopy

from app.domain import habitat_skills
from app.postgres_game_combat import automatic_turn, record_action, strike
from app.postgres_game_tactics import execute_skill


class HabitatSkillTests(unittest.TestCase):
    def setUp(self):
        self.hero = dict(id="hero", side="ally", hp=30, maxHp=30, attack=10, spiritHundredths=100,
                         ap=10, position=dict(column=1, row=1))
        self.mouse = dict(id="mouse", side="enemy", appearance="stone-ear-vole",
                          hp=60, maxHp=60, defense=0, position=dict(column=2, row=1))
        self.weasel = dict(id="weasel", side="enemy", appearance="reed-weasel",
                           hp=20, position=dict(column=1, row=2))
        self.battle = dict(units=[self.hero, self.mouse, self.weasel], turnId=1,
                           damageRandom=dict(seed="4", counter=0))

    def test_miss_preserves_cover_and_reconnect_replays_damage(self):
        automatic_turn(self.battle, self.mouse, [self.hero])
        automatic_turn(self.battle, self.weasel, [self.hero])
        self.assertEqual([entry["action"] for entry in self.battle["spectatorActions"]], ["SKILL", "SKILL"])
        self.assertEqual([entry["actionId"] for entry in self.battle["spectatorActions"]],
                         ["rock-crevice", "mud-splash"])
        saved = deepcopy(self.battle)
        for battle in (self.battle, saved):
            hero, mouse, weasel = battle["units"]
            damage = strike(battle, hero, mouse)
            self.assertEqual(damage, 0)
            record_action(battle, 0, "ATTACK", 1, damage=damage)
            self.assertEqual(battle["spectatorActions"][-1]["presentation"]["outcomes"], ["miss"])
            self.assertNotIn("mudObscured", hero)
            self.assertTrue(mouse["creviceCover"])
            self.assertLessEqual(strike(battle, hero, mouse), 5)
            self.assertNotIn("creviceCover", mouse)
            self.assertIsNone(habitat_skills.begin_action(weasel, [hero]))
        self.assertEqual(saved, self.battle)

    def test_cover_expires_without_hit_and_cannot_repeat(self):
        self.hero["position"]["column"] = 0
        self.assertIsNone(habitat_skills.begin_action(self.mouse, [self.hero]))
        self.hero["position"]["column"] = 1
        automatic_turn(self.battle, self.mouse, [self.hero])
        self.assertIsNone(habitat_skills.begin_action(self.mouse, [self.hero]))
        self.assertNotIn("creviceCover", self.mouse)

    def test_magic_bypasses_both_effects_and_physical_skill_consumes_them(self):
        automatic_turn(self.battle, self.mouse, [self.hero])
        automatic_turn(self.battle, self.weasel, [self.hero])
        action = dict(effect="magic_damage", powerBasisPoints=10000, drainBasisPoints=0, apCost=1)
        execute_skill(self.battle, self.hero, action, self.mouse, "magic")
        self.assertTrue(self.mouse["creviceCover"])
        self.assertTrue(self.hero["mudObscured"])
        self.battle["damageRandom"] = dict(seed="0", counter=0)
        action.update(effect="physical_damage")
        hit = {}
        execute_skill(self.battle, self.hero, action, self.mouse, "physical", hit=hit)
        self.assertTrue(0 < hit["damage"] <= 5)
        self.assertNotIn("creviceCover", self.mouse)
        self.assertNotIn("mudObscured", self.hero)

    def test_odd_damage_rounds_up_once(self):
        del self.battle["damageRandom"]
        self.hero["attack"] = 9
        automatic_turn(self.battle, self.mouse, [self.hero])
        self.assertEqual(strike(self.battle, self.hero, self.mouse), 5)
        self.assertEqual(strike(self.battle, self.hero, self.mouse), 9)

    def test_missed_physical_skill_neither_pushes_nor_drains(self):
        automatic_turn(self.battle, self.weasel, [self.hero])
        self.hero.update(hp=15)
        action = dict(effect="physical_drain", powerBasisPoints=10000, drainBasisPoints=10000, apCost=1)
        hit = {}
        execute_skill(self.battle, self.hero, action, self.mouse, "longsword_push_kick", hit=hit)
        self.assertEqual(hit["damage"], 0)
        self.assertEqual(self.mouse["position"], dict(column=2, row=1))
        self.assertEqual((self.hero["hp"], self.mouse["hp"]), (15, 60))
        self.assertNotIn("mudObscured", self.hero)

    def test_mud_does_not_stack_or_spend_second_weasels_action(self):
        second = deepcopy(self.weasel)
        automatic_turn(self.battle, self.weasel, [self.hero])
        self.assertIsNone(habitat_skills.begin_action(second, [self.hero]))
        self.assertNotIn("habitatSkillUsed", second)
        strike(self.battle, self.hero, self.mouse)
        self.assertIsNone(habitat_skills.begin_action(self.weasel, [self.hero]))
        self.assertIsNotNone(habitat_skills.begin_action(second, [self.hero]))
