import unittest

from app.domain import spore_snail as spores


class SporeSnailTests(unittest.TestCase):
    def setUp(self):
        self.snail = dict(appearance="spore-snail", hp=24, position=dict(column=2, row=2))
        self.hero = dict(id="hero", hp=8, position=dict(column=1, row=2))
        self.enemies = [self.snail]

    def test_only_original_attacker_advances_warning(self):
        spores.warn_on_hit(self.snail, self.hero, 4)
        ally = dict(id="ally")
        spores.warn_on_hit(self.snail, ally, 3)
        spores.finish_action(ally, self.enemies)
        self.assertFalse(spores.release_spores(self.snail, [self.hero]))
        self.hero["position"]["column"] = 0
        spores.finish_action(self.hero, self.enemies)
        self.assertTrue(spores.release_spores(self.snail, [self.hero]))
        self.assertNotIn("sporePoisonActions", self.hero)
        spores.warn_on_hit(self.snail, self.hero, 1)
        self.assertEqual(self.snail["sporePhase"], "spent")

    def test_refresh_and_expiry(self):
        self.hero["sporePoisonActions"] = 2
        spores.warn_on_hit(self.snail, self.hero, 1)
        spores.finish_action(self.hero, self.enemies)
        self.assertTrue(spores.release_spores(self.snail, [self.hero]))
        self.assertEqual([spores.finish_action(self.hero, self.enemies) for _ in range(3)], [2, 2, 0])
        self.assertEqual(self.hero["hp"], 2)

    def test_no_warning_on_zero_damage_or_other_species_and_no_posthumous_release(self):
        spores.warn_on_hit(self.snail, self.hero, 0)
        self.assertNotIn("sporePhase", self.snail)
        other = dict(appearance="slime", hp=2)
        spores.warn_on_hit(other, self.hero, 1)
        self.assertNotIn("sporePhase", other)
        spores.warn_on_hit(self.snail, self.hero, 1)
        self.snail["hp"] = 0
        spores.finish_action(self.hero, self.enemies)
        self.assertFalse(spores.release_spores(self.snail, [self.hero]))


class SporeCombatTests(unittest.TestCase):
    def test_warning_release_and_fractional_health(self):
        from types import SimpleNamespace
        from app.postgres_game_combat import turn

        hero = dict(id="hero", side="ally", hp=9, attack=4, defense=1, range=[1, 1],
                    position=dict(column=0, row=0))
        snail = dict(id="enemy", side="enemy", appearance="spore-snail", hp=20, attack=2,
                     defense=1, range=[1, 1], position=dict(column=1, row=0))
        battle = dict(units=[hero, snail], turnId=1,
                      battlefield=dict(columns=3, rows=1, blocked=[], elevations=[[0]*3]))
        player = dict(hp=8, hpFractionHundredths=30, healthPrecisionPolicyVersion=1)
        turn(battle, SimpleNamespace(turnId=1, type="ATTACK", targetId="enemy"), player)
        self.assertEqual(snail["sporePhase"], "warning")
        self.assertNotIn("sporePoisonActions", hero)
        turn(battle, SimpleNamespace(turnId=2, type="GUARD"), player)
        self.assertEqual(hero["sporePoisonActions"], 2)
        self.assertEqual(hero["hp"], 9)
        turn(battle, SimpleNamespace(turnId=3, type="GUARD"), player)
        self.assertEqual(hero["sporePoisonActions"], 1)
        self.assertEqual((hero["hp"], player["hp"], player["hpFractionHundredths"]), (6, 5, 30))

    def test_automatic_ally_hit_then_avoidance(self):
        from app.postgres_game_combat import automatic_turn, record_action

        ally = dict(id="ally", side="ally", hp=4, position=dict(column=1, row=0))
        snail = dict(id="enemy", side="enemy", appearance="spore-snail", hp=20,
                     position=dict(column=2, row=0))
        battle = dict(units=[ally, snail], turnId=1)
        record_action(battle, 0, "ATTACK", 1, damage=2)
        self.assertEqual(automatic_turn(battle, snail, [ally]), 0)
        ally["position"]["column"] = 0
        record_action(battle, 0, "MOVE")
        self.assertEqual(automatic_turn(battle, snail, [ally]), 0)
        self.assertEqual(snail["sporePhase"], "spent")
        self.assertNotIn("sporePoisonActions", ally)


class SporeFieldTests(unittest.TestCase):
    def test_field_slot_supplies_sprite_without_disclosing_spawn_data(self):
        from app.field_monster_view import project_field_monster

        symbol = dict(id="slot", state="AVAILABLE", encounterId="private")
        field = dict(slots=dict(slot=dict(encounter=dict(speciesId="spore-snail", sizeClass="medium"))),
                     species={"spore-snail": dict(name="독갓달팽이", englishName="Spore Snail", hp=28)})
        view = project_field_monster(symbol, field)
        self.assertEqual((view["monsterTypeId"], view["sizeClass"]), ("spore-snail", "medium"))
        self.assertEqual(view["nameTranslations"]["en"], "Spore Snail")
        self.assertNotIn("encounterId", view)
        self.assertNotIn("hp", view)
        self.assertNotIn("monsterTypeId", symbol)
        self.assertEqual(project_field_monster(symbol, {}), dict(id="slot", state="AVAILABLE"))


class SporeAttackTests(unittest.TestCase):
    def test_spent_snail_only_considers_basic_attack(self):
        from unittest.mock import patch
        from app.postgres_game_monsters import decide

        snail = dict(sporePhase="spent", ap=6, basicAttackAvailable=True, range=[1, 1],
                     battleSkillActions=dict(hunting_strike={}))
        with patch("app.postgres_game_monsters.can_use_skill") as check_skill, patch(
                "app.postgres_game_monsters.attack_approach", return_value=None) as approach:
            decide({}, snail, [dict(hp=5)])
        check_skill.assert_not_called()
        self.assertEqual(approach.call_args.args[-1], [([1, 1], 3)])
        self.assertIn("hunting_strike", snail["battleSkillActions"])
