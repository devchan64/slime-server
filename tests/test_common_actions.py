"""같은 편성으로 직접 명령과 자동 전투의 공통 행동 판정을 확인한다."""
from copy import deepcopy
from unittest import TestCase
from uuid import uuid4

from app.domain import common_actions as common
from app.postgres_game_battle_view import skill_options
from app.postgres_game_combat import automatic_turn, strike, party_turn_end, turn
from app.battle_commands import Action
from app.postgres_game_monsters import equip_monster, profiles
from app.postgres_game_tactics import capture_tactics, execute_skill, recover_ap, skill_choice


def cell(column, row=1):
    return dict(column=column, row=row)


class CommonActions(TestCase):
    def setUp(self):
        self.hero = dict(id="hero", side="ally", hp=100, maxHp=100, attack=20, defense=0,
                         position=cell(1), range=[1, 1], equipment=dict(slots={}), basicAttackAvailable=True)
        self.enemy = dict(self.hero, id="enemy", side="enemy", position=cell(2))
        self.battle = dict(id=str(uuid4()), turnId=1, status="ACTIVE", participants=["hero"],
                           units=[self.hero, self.enemy], battlefield=dict(columns=5, rows=3, blocked=[],
                           elevations=[[0]*5 for _ in range(3)]))
        self.actions = [common.BODY_CHECK, common.CHARGE, common.CROUCH, common.RETREAT]
        for actor in self.battle["units"]:
            capture_tactics(actor, dict(attributes=dict(body=10, spirit=1),
                skills=dict(physical_activity=1, defense_technique=1, mobility_technique=1),
                battleActionLoadout=self.actions))

    def use(self, key, target):
        choice = skill_choice(self.battle, self.hero, dict(actionId=key, targetId=target["id"]))
        self.assertIsNotNone(choice)
        execute_skill(self.battle, self.hero, choice[1], target, key)

    def test_profiles_match_explicit_ordered_selection(self):
        base, variants, _ = profiles()
        for name, profile in (base | variants).items():
            with self.subTest(profile=name):
                unit = {}
                equip_monster(unit, profile.get("baseSpecies", name), name if name in variants else None)
                self.assertEqual(unit["battleActionLoadout"], profile["battleActionLoadout"])
                self.assertEqual(set(unit["battleSkillActions"]) - {"physical_guard"},
                                 set(profile["battleActionLoadout"]))
                self.assertTrue(all(a["apCost"] <= unit["maxAp"] for a in unit["battleSkillActions"].values()))

    def test_body_check(self):
        before = self.hero["ap"]
        self.use(common.BODY_CHECK, self.enemy)
        self.assertEqual((self.enemy["hp"], self.hero["ap"]), (76, before - 4))

    def test_body_check_bonus_precedes_defense_and_matches_preview(self):
        from app.postgres_game_achievements import skill_definitions
        from app.postgres_game_tactics import skill_damage

        definitions = skill_definitions()["physical_activity"]["actions"]
        entry = next(action for action in definitions if action["actionId"] == common.BODY_CHECK)
        self.assertEqual(entry["minimumAttackBonus"], 1)
        action = self.hero["battleSkillActions"][common.BODY_CHECK]
        self.assertEqual(action["minimumAttackBonus"], 1)
        for attack, expected in ((3, 4), (4, 5), (5, 6), (9, 10), (20, 24)):
            self.hero.update(attack=attack)
            self.assertEqual(skill_damage(self.hero, action, self.enemy, 1), expected)
        self.hero.update(attack=4)
        self.enemy.update(defense=2)
        self.assertEqual(skill_damage(self.hero, action, self.enemy, 2), 1)
        legacy = action.copy()
        legacy.pop("minimumAttackBonus")
        self.assertEqual(skill_damage(self.hero, legacy, self.enemy, 1), 2)
        preview = next(row for row in skill_options(self.battle, self.hero)
                       if row["actionId"] == common.BODY_CHECK)
        self.assertEqual(preview["targets"][0]["damage"], 3)
        self.use(common.BODY_CHECK, self.enemy)
        self.assertEqual(self.enemy["hp"], 97)

    def test_body_check_is_chosen_only_when_it_adds_damage(self):
        from app.postgres_game_monsters import attack_choice

        self.enemy.update(attack=3, ap=4, monsterActionPolicy=1)
        action = self.enemy["battleSkillActions"][common.BODY_CHECK]
        for defense, expected in ((1, common.BODY_CHECK), (6, "physical_activity")):
            self.hero.update(defense=defense)
            choice = attack_choice(self.battle, self.enemy, self.hero, {common.BODY_CHECK: action})
            self.assertEqual(choice.action_id, expected)

    def test_charge_requires_open_straight_path(self):
        self.enemy["position"] = cell(3)
        self.battle["battlefield"]["blocked"] = [cell(2)]
        before = deepcopy(self.battle)
        with self.assertRaises(ValueError):
            execute_skill(self.battle, self.hero, self.hero["battleSkillActions"][common.CHARGE],
                          self.enemy, common.CHARGE)
        self.assertEqual(before, self.battle)
        self.battle["battlefield"]["blocked"] = []
        self.enemy["position"] = cell(2, 2)
        self.assertIsNone(skill_choice(self.battle, self.hero, dict(actionId=common.CHARGE)))
        self.enemy["position"] = cell(3)
        self.use(common.CHARGE, self.enemy)
        self.assertEqual(self.hero["position"], cell(2))
        self.assertEqual(self.hero["ap"], before["units"][0]["ap"] - 4)
        self.assertEqual(self.enemy["hp"], 80)

    def test_retreat_requires_escape_and_cannot_repeat(self):
        self.battle["battlefield"]["blocked"] = [cell(0), cell(1, 0), cell(1, 2)]
        self.assertIsNone(skill_choice(self.battle, self.hero, dict(actionId=common.RETREAT)))
        self.battle["battlefield"]["blocked"] = [cell(1, 0), cell(1, 2)]
        before = self.hero["ap"]
        self.use(common.RETREAT, self.hero)
        self.assertEqual((self.hero["position"], self.hero["ap"]), (cell(0), before - 2))
        self.enemy["position"] = cell(1)
        recover_ap(self.hero)
        self.assertIsNone(skill_choice(self.battle, self.hero, dict(actionId=common.RETREAT)))

    def test_crouch_once_and_expiry(self):
        self.use(common.CROUCH, self.hero)
        self.assertEqual(strike(self.battle, self.enemy, self.hero), 10)
        self.assertEqual(strike(self.battle, self.enemy, self.hero), 20)
        recover_ap(self.hero)
        self.assertIsNone(skill_choice(self.battle, self.hero, dict(actionId=common.CROUCH)))
        self.hero[common.CROUCHING] = 5000
        recover_ap(self.hero)
        self.assertNotIn(common.CROUCHING, self.hero)

    def test_automatic_charge_and_self_defense(self):
        self.enemy.update(combatSkillPolicy=1, position=cell(3))
        automatic_turn(self.battle, self.enemy, [self.hero])
        self.assertEqual(self.enemy["position"], cell(2))
        self.assertEqual(self.hero["hp"], 80)
        self.enemy["hp"] = 50
        automatic_turn(self.battle, self.enemy, [self.hero])
        self.assertIn(common.CROUCHING, self.enemy)

    def test_insufficient_ap(self):
        self.hero["ap"] = 1
        before = deepcopy(self.battle)
        self.assertFalse(any(item["targets"] for item in skill_options(self.battle, self.hero)))
        self.assertEqual(before, self.battle)

    def test_party_enemy_retreat_ends_turn_with_ap_remaining(self):
        self.enemy.update(combatSkillPolicy=1, hp=45)
        self.enemy["battleSkillActions"].pop(common.CROUCH)
        self.battle.update(actorIndex=0)
        party_turn_end(self.battle, [self.enemy])
        self.assertEqual(len(self.battle["spectatorActions"]), 1)
        self.assertEqual(self.battle["spectatorActions"][0]["actionId"], common.RETREAT)
        self.assertGreater(self.enemy["ap"], 0)

    def test_player_charge_logs_one_step_and_one_cost(self):
        self.enemy["position"] = cell(3)
        command = Action(type="SKILL", actionId=common.CHARGE, targetId=self.enemy["id"],
                         turnId=1, battleId=self.battle["id"], endTurn=False)
        turn(self.battle, command, dict(hp=100))
        entry, = self.battle["spectatorActions"]
        self.assertEqual((entry["path"], entry["damage"], entry["apCost"]), ([cell(2)], 20, 4))

    def test_preview_does_not_consume_crouch(self):
        self.enemy[common.CROUCHING] = 5000
        preview = next(item for item in skill_options(self.battle, self.hero)
                       if item["actionId"] == common.BODY_CHECK)
        self.assertEqual(preview["targets"][0]["damage"], 12)
        self.assertIn(common.CROUCHING, self.enemy)
        self.use(common.BODY_CHECK, self.enemy)
        self.assertEqual(self.enemy["hp"], 88)

    def test_zero_damage_crouch_skips_random_draw(self):
        from app.postgres_game_battle_view import basic_options
        self.enemy.update(defense=100, crouching=5000)
        self.battle.update(damageRandom=dict(seed="0", counter=0))
        basic = basic_options(self.battle, self.hero, self.hero["position"])[1][0]
        skill = next(row for row in skill_options(self.battle, self.hero)
                     if row["actionId"] == common.BODY_CHECK)["targets"][0]
        for preview in (basic, skill):
            self.assertEqual((preview["minimumDamage"], preview["damage"]), (0, 0))
        self.assertEqual(strike(self.battle, self.hero, self.enemy), 0)
        self.assertNotIn(common.CROUCHING, self.enemy)
        self.enemy[common.CROUCHING] = 5000
        self.use(common.BODY_CHECK, self.enemy)
        self.assertEqual(self.battle["damageRandom"]["counter"], 0)
        self.assertNotIn(common.CROUCHING, self.enemy)

    def test_missed_melee_preserves_crouch(self):
        self.hero.update(mudObscured=True)
        self.enemy[common.CROUCHING] = 5000
        self.battle.update(damageRandom=dict(seed="4", counter=0))
        self.assertEqual(strike(self.battle, self.hero, self.enemy), 0)
        self.assertIn(common.CROUCHING, self.enemy)

    def test_monster_slot_tie_preserves_legacy_choice_and_extra_cost(self):
        from app.postgres_game_monsters import attack_choice

        actor = self.enemy
        actor.update(ap=5, basicAttackAvailable=True)
        capture_tactics(actor, dict(attributes=dict(body=5, spirit=1), skills=dict(hunting=1),
                                   battleActionLoadout=["hunting_strike"]))
        strike = actor["battleSkillActions"]["hunting_strike"]
        attacks = dict(hunting_strike=strike)

        def chosen():
            return attack_choice(self.battle, actor, self.hero, attacks).action_id

        self.assertEqual(chosen(), "physical_activity")
        actor.update(monsterActionPolicy=1)
        self.assertEqual(chosen(), "hunting_strike")
        strike.update(apCost=4)
        self.assertEqual(chosen(), "physical_activity")

    def test_early_care_preserves_attack_budget_and_restores_urgent_priority(self):
        from app.postgres_game_monsters import decide

        actor = self.enemy
        capture_tactics(actor, dict(attributes=dict(body=7, spirit=7),
                        skills=dict(physical_activity=2, healing_magic=7),
                        battleActionLoadout=["healing_weave", "healing_mend", "healing_restore"]))
        actor.update(hp=75, ap=12)

        def choose():
            choice, _ = decide(self.battle, actor, [self.hero])
            return choice[0] if isinstance(choice, tuple) else choice

        self.assertEqual(choose(), "ATTACK")
        actor.update(monsterActionPolicy=1)
        before = deepcopy(self.battle)
        self.assertEqual(choose(), "healing_weave")
        self.assertEqual(self.battle, before)
        actor.update(hp=76)
        self.assertEqual(choose(), "ATTACK")
        actor.update(hp=75, ap=6)
        self.assertEqual(choose(), "ATTACK")
        actor.update(hp=10, ap=12)
        self.assertEqual(choose(), "healing_restore")
