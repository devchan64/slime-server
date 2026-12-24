from unittest import TestCase
from unittest.mock import patch

from app.postgres_game_combat import automatic_action, automatic_turn
from app.postgres_game_tactics import equip_guild_novice, skill_choice


class GuildSpear(TestCase):
    def test_contract_snapshot(self):
        for steps, maximum in [(1, 6), (2, 16), (3, None)]:
            with self.subTest(steps=steps):
                actor = dict(id="loan:a", owner="loan:a", side="ally", sourceKind="GUILD",
                             hp=10, ap=4, attack=20, position=dict(column=0,row=0),
                             equipment=dict(slots={}))
                enemy = dict(id="b", side="enemy", hp=30, maxHp=30, defense=4,
                             position=dict(column=steps,row=0))
                battle = dict(units=[actor, enemy], turnId=1)
                equip_guild_novice(actor)
                self.assertIsNone(skill_choice(battle, dict(actor, sourceKind="USER"), dict(actionId="spear_thrust")))
                if maximum is None:
                    self.assertEqual(automatic_action(battle, actor, enemy), "APPROACH")
                    continue
                with patch("app.postgres_game_tactics.roll_attack_damage", return_value=maximum) as roll:
                    automatic_turn(battle, actor, [enemy])
                    roll.assert_called_once_with(battle, maximum)
                self.assertEqual(enemy["hp"], 30 - maximum)
                from app.postgres_game_tactics import skill_damage
                guard = dict(enemy, position=dict(column=3-steps, row=0))
                skill = actor["battleSkillActions"]["spear_thrust"]
                self.assertEqual(skill_damage(actor, skill, guard, 1, intended=enemy), maximum)
                self.assertEqual(actor["ap"], 1)
                self.assertEqual(automatic_action(battle, actor, enemy), "END_TURN")
                self.assertEqual(battle["spectatorActions"][-1]["presentation"]["motion"], "thrust")
