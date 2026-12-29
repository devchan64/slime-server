"""공개 전투 사본에서 호위자 선택과 실제 행동 결과를 함께 확인한다."""
from copy import deepcopy
from fractions import Fraction
from itertools import product
from unittest import TestCase
from unittest.mock import patch

from app import escort_ai
from app.postgres_game_battle_view import action_log
from app.domain import battle_priorities
from app.postgres_game_combat import automatic_action, automatic_turn, player_auto_step
from app.guard_links import release_broken_links
from app.postgres_game_tactics import GUILD_THRUST, equip_guild_novice, hit_target
from app.story_companions import companion_unit


def cell(x, y=0):
    return dict(column=x, row=y)


class EscortTests(TestCase):
    def setUp(self):
        self.hero = dict(id="leader", side="ally", position=cell(0), hp=10, maxHp=10, defense=1)
        self.actor = companion_unit("raon", cell(1), "defender")
        self.enemy = dict(id="foe", side="enemy", position=cell(2), hp=30, maxHp=30,
                          defense=1, attack=4, range=[2, 2])
        board = dict(columns=6, rows=2, elevations=[[0]*6 for _ in range(2)], blocked=[])
        self.battle = dict(turnId=4, units=[self.hero, self.enemy, self.actor], battlefield=board)

    def choice(self):
        original = deepcopy(self.battle)
        result = automatic_action(self.battle, self.actor, self.enemy)
        self.assertEqual(self.battle, original)
        return result

    def test_no_threat_and_lethal_intercept(self):
        self.actor.update(hp=1)
        self.enemy.update(attack=99, range=[1, 1])
        self.assertEqual(self.choice(), "ATTACK")
        self.enemy["range"] = [1, 2]
        self.assertEqual(self.choice()[0], "escort_rally_guard")
        self.actor["hp"] = 10
        self.assertEqual(self.choice()[0], "escort_rally_guard")
        self.actor.update(hp=5, hpOffset=0)
        self.enemy["attack"] = 2
        self.assertEqual(self.choice()[0], "escort_rally_guard")

    def test_random_damage_distribution(self):
        for caps in ([4], [2, 4], [1, 2, 3]):
            rolls = [sum(x) for x in product(*(range(1, n+1) for n in caps))]
            for hp in range(1, sum(caps)+2):
                self.assertEqual(escort_ai.damage_risk(caps, hp, True),
                                 (Fraction(sum(rolls), len(rolls)),
                                  Fraction(sum(x >= hp for x in rolls), len(rolls))))

    def test_random_half_risk_excluded_and_no_rng_consumption(self):
        self.battle.update(damageRandom=dict(seed="test", counter=4), movementRandom=dict(counter=8))
        self.actor.update(hp=6, ap=2)
        self.enemy.update(attack=12)
        # 최대 10, HP 6이면 6~10에서 쓰러진다. 방어 AP가 없으면 보호 금지.
        self.assertEqual(self.choice()[0], "escort_rally_guard")
        self.actor["ap"] = 3
        self.assertEqual(self.choice()[0], "escort_protect")

    def test_one_strike_per_attacker(self):
        self.enemy.update(attack=9, range=[1, 2])
        forecast = [(self.enemy, list(escort_ai.attack_options(self.enemy)))]
        self.assertEqual(escort_ai.incoming_risk(forecast, self.actor, False, self.hero), (8, 0))
        self.assertEqual(escort_ai.incoming_risk(forecast * 2, self.actor, False, self.hero), (16, 1))

    def test_protection_reuses_direct_forecast_and_preserves_random_state(self):
        self.battle.update(damageRandom=dict(seed="sample", counter=7))
        self.actor.update(hp=6, ap=2)
        self.enemy.update(attack=12, range=[1, 2])
        enemies = [(self.enemy, list(escort_ai.attack_options(self.enemy)))]
        protect = ("protect", dict(apCost=2), self.hero)
        before = deepcopy(self.battle)
        with patch.object(escort_ai, "damage_cap", wraps=escort_ai.damage_cap) as cap:
            escort_ai.raon_contact(self.actor, self.hero, enemies, True, None, protect)
        # 보호 대상의 원래 위험, 라온 직접 피격, 대신 피격을 각각 한 번만 평가한다.
        self.assertEqual(cap.call_count, 3)
        self.assertEqual(self.battle, before)

    def test_guard_price_changes_swap_and_automatic_defense(self):
        # 기존 저장 전투는 공통 방어 가격을 유지한다.
        self.actor.pop("skillDefenseVersion")
        self.battle.update(guardApCost=2)
        self.hero.update(hp=8, hpOffset=50)
        self.actor.update(ap=4)
        self.assertEqual(self.choice()[0], "escort_protect")
        self.actor.update(ap=5)
        self.assertEqual(self.choice()[0], "escort_swap_positions")
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertEqual(self.actor["ap"], 2)
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertTrue(self.actor["guard"])
        self.assertEqual(self.actor["ap"], 0)
        swap, guard = self.battle["spectatorActions"]
        self.assertEqual((swap["apCost"], swap["apAfter"]), (3, 2))
        self.assertEqual((guard["apCost"], guard["apAfter"]), (2, 0))

    def test_swap_thresholds_and_stop_after_rescue(self):
        self.hero.update(hp=8, hpOffset=50)
        self.actor["ap"] = 3
        self.assertEqual(self.choice()[0], "escort_protect")
        self.actor["ap"] = 4
        self.assertEqual(self.choice()[0], "escort_swap_positions")
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertEqual(self.hero["position"], cell(1))
        self.assertEqual(self.actor["ap"], 1)
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertTrue(self.actor["guard"])
        self.assertEqual(self.battle["spectatorActions"][-1]["actionId"], "physical_guard")

    def test_prevent_risky_swap_and_double_protection(self):
        self.hero["hp"] = 5
        self.enemy["attack"] = 30
        self.assertEqual(self.choice()[0], "escort_rally_guard")
        self.hero["protectedById"] = "another"
        self.assertNotIsInstance(self.choice(), tuple)

    def test_guard_route_order_can_ignore_threats_at_equal_cost(self):
        self.actor.update(position=cell(0), ap=6)
        self.hero.update(position=cell(2, 1))
        self.enemy.update(position=cell(5))

        def choose():
            return escort_ai.approach_ally(
                self.battle, self.actor, self.hero, "escort_protect", lambda pos: int(pos == cell(2)),
            ).position

        self.assertEqual(choose(), cell(0, 1))
        with patch.object(battle_priorities, "guard_route", lambda route: (route.cost,)):
            self.assertEqual(choose(), cell(1))
        self.assertEqual(choose(), cell(0, 1))

    def test_interception_order_can_prefer_a_specific_enemy(self):
        self.hero.update(position=cell(2, 1))
        self.actor.update(position=cell(2))
        self.enemy.update(position=cell(0), move=3)
        other = dict(self.enemy, id="other", position=cell(5))
        self.battle["units"].append(other)

        def choose():
            return escort_ai.interception(self.battle, self.actor, [self.hero], [self.enemy, other]).position

        self.assertEqual(choose(), cell(1))
        with patch.object(battle_priorities, "interception", lambda plan: (plan.enemy is not other,)):
            self.assertEqual(choose(), cell(3))
        self.assertEqual(choose(), cell(1))

    def test_protection_approach_requires_usable_adjacent_skill(self):
        self.hero.update(hp=4)
        self.actor.update(position=cell(2), ap=4)
        self.enemy.update(position=cell(3), range=[3, 3])
        self.actor.update(feedingAnatomy=False)
        protect = self.actor["battleSkillActions"]["escort_protect"]
        for restriction in (dict(requiredEquipment="shield"), dict(requiresFeedingAnatomy=True),
                            dict(minimumRange=2, maximumRange=2)):
            with self.subTest(restriction=restriction), patch.dict(protect, restriction):
                self.assertEqual(self.choice()[0], "escort_rally_guard")
        self.assertEqual(self.choice().position, cell(1))

    def test_route_reserves_guard_and_maximum_terrain_cost(self):
        self.hero.update(hp=4)
        self.actor.update(position=cell(2), ap=4)
        self.enemy.update(position=cell(3), range=[3, 3])
        self.assertEqual(self.choice().position, cell(1))
        board = self.battle["battlefield"]
        rule = dict(baseCost=1, extraCost=1, extraChanceBasisPoints=1)
        board.update(tiles=["gggggg"]*2, apCosts={"g":rule})
        self.assertEqual(self.choice()[0], "escort_rally_guard")
        self.actor["ap"] = 5
        self.assertEqual(self.choice().position, cell(1))
        board["blocked"] = [cell(1)]
        self.assertEqual(self.choice()[0], "escort_rally_guard")

    def test_guard_forecast_uses_enemy_balance_and_penalty_without_consuming_them(self):
        self.battle.update(apRecoveryPolicyVersion=2, recoveryBasisPoints=5000)
        self.enemy.update(ap=1, maxAp=5, nextTurnApRecoveryPenalty=1)
        self.assertEqual(self.choice(), "ATTACK")
        self.enemy.update(ap=2)
        self.assertEqual(self.choice()[0], "escort_protect")
        self.battle.update(apRecoveryPolicyVersion=1, recoveryBasisPoints=4000)
        self.assertEqual(self.choice(), "ATTACK")
        self.enemy.update(basicAttackAvailable=False, battleSkillActions=dict(
            shot=dict(effect="physical_damage", apCost=2, minimumRange=2, maximumRange=2,
                      powerBasisPoints=10000)))
        self.assertEqual(self.choice(), "ATTACK")
        self.enemy.update(nextTurnApRecoveryPenalty=0)
        self.assertEqual(self.choice()[0], "escort_protect")

    def test_guild_approach_uses_saved_skill_range(self):
        self.actor.update(id="loan:1", owner="loan:1", sourceKind="GUILD", ap=5, maxAp=5)
        self.actor.pop("storyCombatRole")
        equip_guild_novice(self.actor)
        thrust = self.actor["battleSkillActions"][GUILD_THRUST]
        self.battle.update(actorIndex=2)
        self.enemy.update(position=cell(3))
        thrust.update(maximumRange=1)
        self.assertEqual(player_auto_step(self.battle), dict(type="MOVE", position=cell(2)))
        self.assertEqual(self.choice(), "APPROACH")
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertEqual(self.actor["position"], cell(2))
        self.assertEqual(self.choice()[0], GUILD_THRUST)

    def test_guild_does_not_move_for_unusable_thrust(self):
        self.actor.update(id="loan:1", owner="loan:1", sourceKind="GUILD", ap=5, maxAp=5)
        self.actor.pop("storyCombatRole")
        equip_guild_novice(self.actor)
        self.actor["battleSkillActions"][GUILD_THRUST].update(requiredEquipment="spear")
        self.enemy.update(position=cell(5))
        self.assertEqual(self.choice(), "END_TURN")

    def test_guild_thrust_reserves_its_own_cost_when_recovery_is_zero(self):
        self.actor.update(id="loan:1", owner="loan:1", sourceKind="GUILD", ap=3, maxAp=5)
        self.actor.pop("storyCombatRole")
        equip_guild_novice(self.actor)
        self.enemy.update(position=cell(4))
        self.battle.update(actorIndex=2, basicAttackApCost=1, apRecoveryPolicyVersion=2, recoveryBasisPoints=0)
        self.assertEqual(player_auto_step(self.battle)["type"], "END_TURN")
        self.actor.update(ap=4)
        self.assertEqual(player_auto_step(self.battle)["type"], "MOVE")

    def test_guild_approach_uses_thrust_price_instead_of_basic_price(self):
        self.actor.update(id="loan:1", owner="loan:1", sourceKind="GUILD", ap=2, maxAp=5)
        self.actor.pop("storyCombatRole")
        equip_guild_novice(self.actor)
        self.enemy.update(position=cell(5))
        self.battle.update(basicAttackApCost=1, apRecoveryPolicyVersion=1, recoveryBasisPoints=4000)
        self.assertEqual(self.choice(), "END_TURN")
        self.battle.update(basicAttackApCost=5, recoveryBasisPoints=6000)
        self.assertEqual(self.choice(), "APPROACH")

    def test_interception_checks_terrain_after_enemy_recovery_without_drawing(self):
        self.actor.update(ap=5, maxAp=5)
        self.enemy.update(position=cell(5), range=[1, 1], ap=0, maxAp=3)
        self.battle.update(movementRandom=dict(seed="sample", counter=7))
        plain = dict(baseCost=1, extraCost=0, extraChanceBasisPoints=0)
        mud = dict(baseCost=1, extraCost=1, extraChanceBasisPoints=10000)
        board = self.battle["battlefield"]
        board.update(tiles=["ggggmg", "gggggg"], apCosts=dict(g=plain, m=mud))
        # 적이 세 칸을 가야 대형에 닿는다. 첫 칸에서 반드시 추가 AP를 내면 두 칸만 간다.
        self.assertEqual(self.choice(), "GUARD")
        mud.update(extraChanceBasisPoints=9999)
        self.assertEqual(self.choice().position, cell(2))
        board.update(tiles=["ggmggg", "gggggg"])
        mud.update(extraChanceBasisPoints=10000)
        self.assertEqual(self.choice().position, cell(2))
        board.update(blocked=[cell(3)])
        self.assertEqual(self.choice(), "GUARD")

    def test_interception_fallback_respects_enemy_recovery(self):
        self.enemy.update(position=cell(5), range=[1, 1], ap=0, maxAp=6)
        self.battle.update(apRecoveryPolicyVersion=2, recoveryBasisPoints=4000)
        self.assertEqual(self.choice(), "GUARD")
        self.enemy.update(ap=1)
        self.assertEqual(self.choice().position, cell(2))
        self.enemy.update(ap=-3, move=3)
        self.assertEqual(self.choice().position, cell(2))

    def test_attack_skill_uses_max_ap_and_usable_equipment(self):
        skill = dict(effect="physical_damage", requiredEquipment="longsword", minimumRange=2,
                     maximumRange=2, apCost=3, powerBasisPoints=10000, requiresFeedingAnatomy=True)
        weapon = dict(category="longsword", currentDurability=1)
        self.enemy.update(basicAttackAvailable=False, ap=0, maxAp=3, feedingAnatomy=True,
                          equipment=dict(slots=dict(main_hand=weapon)), battleSkillActions={"strike":skill})
        self.assertEqual(self.choice()[0], "escort_protect")
        for key, invalid in (("feedingAnatomy", False), ("maxAp", 2)):
            before = self.enemy[key]
            self.enemy[key] = invalid
            self.assertFalse(list(escort_ai.attack_options(self.enemy)))
            self.enemy[key] = before
        weapon["currentDurability"] = 0
        self.assertFalse(list(escort_ai.attack_options(self.enemy)))

    def test_loan_and_player_priorities(self):
        self.actor.pop("storyCombatRole")
        self.actor.pop("storyCompanion")
        self.actor["id"] = "loan:a"
        self.enemy["range"] = [1, 2]
        self.assertEqual(self.choice(), "ATTACK")
        self.hero["hp"] = 3
        self.assertEqual(self.choice()[0], "escort_protect")
        self.battle["actorIndex"] = 2
        self.assertEqual(player_auto_step(self.battle)["targetId"], "leader")
        self.actor["automaticPattern"] = dict(version=1, rules=[dict(condition="ALWAYS", action="END_TURN")])
        self.assertEqual(self.choice(), "END_TURN")
        self.actor["storyCombatRole"] = "defender"
        self.assertEqual(self.choice(), "END_TURN")

    def test_guard_after_protect(self):
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertEqual(hit_target(self.battle, self.hero), (self.actor, 2))
        self.assertEqual(self.choice(), "GUARD")

    def test_follow_before_contact_and_log_interception(self):
        self.battle.update(id="escort")
        self.actor["position"] = cell(4)
        self.enemy["position"] = cell(5)
        self.assertEqual(self.choice(), escort_ai.EscortStep(cell(3)))
        self.actor["position"] = cell(1)
        self.enemy["position"] = cell(2)
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertEqual(action_log(self.battle)[-1]["escortEffect"], "protect")
        automatic_turn(self.battle, self.enemy, [self.hero])
        hit = action_log(self.battle)[-1]
        self.assertEqual((hit["targetId"], hit["intendedTargetId"]), (self.actor["id"], self.hero["id"]))

    def test_raon_keeps_rally_range_when_intercepting(self):
        # 두 출발점 모두 (4, 7)을 거치면 지휘 범위에서 벗어나지 않고 공격할 수 있다.
        self.hero.update(position=cell(5, 7), hp=35, maxHp=35)
        self.enemy.update(position=cell(4, 6), range=[1, 1])
        self.actor.update(hp=2, maxHp=19)
        self.battle.update(battlefield=dict(columns=12, rows=12, elevations=[[0]*12 for _ in range(12)], blocked=[]))
        for ap, row in [(9, 6), (5, 7)]:
            with self.subTest(row=row):
                self.actor.update(position=cell(3, row), ap=ap)
                self.battle.update(spectatorActions=[])
                if row == 6:
                    automatic_turn(self.battle, self.actor, [self.enemy])
                    self.assertEqual(self.actor["position"], cell(3, 7))
                self.assertEqual(self.choice(), escort_ai.EscortStep(cell(4, 7)))
                automatic_turn(self.battle, self.actor, [self.enemy])
                self.assertEqual(self.choice(), "ATTACK")

    def test_raon_guards_when_only_approach_breaks_formation(self):
        self.hero.update(position=cell(3, 1))
        self.actor.update(position=cell(1, 1), ap=5, hp=2)
        self.enemy.update(position=cell(2, 0), range=[1, 1])
        self.battle["battlefield"]["blocked"] = [cell(2, 1), cell(3, 0)]
        self.assertEqual(self.choice(), "GUARD")
        self.battle["turnId"] += 1
        self.battle["battlefield"]["blocked"].clear()
        self.assertEqual(self.choice(), escort_ai.EscortStep(cell(2, 1)))

    def test_guard_after_attack(self):
        self.enemy["range"] = [1, 1]
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertEqual(self.choice(), "GUARD")

    def test_loan_heals_before_escort(self):
        self.actor.pop("storyCombatRole")
        self.actor.pop("storyCompanion")
        self.hero["hp"] = 2
        self.actor["battleSkillActions"]["heal"] = dict(
            effect="healing", skillId="healing_magic", minimumRange=1, maximumRange=2,
            requiredEquipment=None, apCost=2, powerBasisPoints=10000,
        )
        self.assertEqual(self.choice()[0], "heal")

    def test_escort_step_then_contact_for_loan(self):
        from types import SimpleNamespace
        from app.postgres_game_combat import turn

        self.actor.pop("storyCombatRole")
        self.actor.pop("storyCompanion")
        self.actor.update(id="loan:a", position=cell(2), maxAp=4)
        self.actor["battleSkillActions"].pop("escort_swap_positions")
        self.hero["hp"] = 5
        self.enemy.update(position=cell(3), range=[3, 3])
        self.battle.update(participants=["leader"], hp=10)
        turn(self.battle, SimpleNamespace(turnId=4, type="END_TURN"), dict(hp=10))
        actions = [a["action"] for a in self.battle["spectatorActions"] if a["actorIndex"] == 2]
        self.assertEqual(actions, ["MOVE", "SKILL", "SKILL"])
        self.assertEqual(self.actor["activeGuardId"], "physical_guard")
        self.assertEqual(self.actor["ap"], 0)
        self.assertEqual(self.hero["hp"], 5)

    def test_old_no_actions_and_guard_only(self):
        self.actor.pop("battleSkillActions")
        self.enemy["position"] = cell(5)
        self.assertEqual(self.choice(), "GUARD")
        self.actor.update(storyCombatRole="guardOnly", ap=0)
        automatic_turn(self.battle, self.actor, [self.enemy])
        self.assertNotIn("guard", self.actor)
        self.assertEqual(self.battle["spectatorActions"][-1]["action"], "END_TURN")

    def test_interception_respects_explicit_movement_and_ap_fallbacks(self):
        self.enemy.update(position=cell(5), range=[1, 1], move=2, maxAp=5)

        def intercept():
            return escort_ai.interception(self.battle, self.actor, [self.hero], [self.enemy])

        self.assertEqual(intercept(), "GUARD")
        self.enemy["move"] = 3
        self.assertEqual(intercept().position, cell(2))
        self.actor["ap"] = 1
        self.assertEqual(intercept(), "GUARD")
        self.actor["ap"] = 0
        self.assertEqual(intercept(), "END_TURN")

    def test_overlapping_enemy_attacks_count_as_one_threat(self):
        self.enemy.update(maxAp=5, battleSkillActions=dict(
            ranged=dict(effect="physical_damage", apCost=2, minimumRange=1, maximumRange=3),
        ))
        forecasts = [(self.enemy, list(escort_ai.attack_options(self.enemy)))]
        self.assertEqual(len(forecasts[0][1]), 2)
        self.assertEqual(escort_ai.threat_count(forecasts, self.hero["position"]), 1)

    def test_intercept_stays_near_allies(self):
        self.enemy.update(position=cell(5), range=[1, 1], maxAp=3)
        self.assertEqual(self.choice().position, cell(2))
        self.actor["position"] = cell(2)
        self.assertEqual(self.choice(), "GUARD")
        self.actor["position"] = cell(1)
        self.enemy["maxAp"] = 2
        self.assertEqual(self.choice(), "GUARD")


class GuardForecastTests(TestCase):
    def test_intercept_uses_ward_range_and_guards_doubled_defense(self):
        actor = dict(id="loan:1", owner="loan:1", sourceKind="GUILD", side="ally",
                     attack=19, position=cell(0))
        equip_guild_novice(actor)
        skill = actor["battleSkillActions"][GUILD_THRUST]
        guard = dict(position=cell(2), defense=2, hp=6)
        ward = dict(position=cell(1), defense=99)
        enemies = [(actor, [(1, 1, skill)])]
        self.assertEqual(escort_ai.incoming_risk(enemies, guard, False, ward), (5, 0))
        self.assertEqual(guard["position"], cell(2))

    def test_broken_link_does_not_clear_replacement(self):
        ward = dict(id=1, hp=10, protectedById=3, position=cell(0))
        guard = dict(id=2, hp=10, protectingId=1, position=cell(1))
        battle = dict(units=[ward, guard], battlefield=dict(elevations=[[0, 2]]))
        release_broken_links(battle)
        self.assertNotIn("protectingId", guard)
        self.assertEqual(ward["protectedById"], 3)
        self.assertEqual(hit_target(battle, ward), (ward, 1))


class AutomaticHealingTests(TestCase):
    def test_both_controllers_use_exact_half_and_cheapest_equal_heal(self):
        from app.postgres_game_monsters import decide
        from app.postgres_game_tactics import skill_choice

        skill = dict(effect="healing", requiredEquipment=None, minimumRange=1, maximumRange=2,
                     apCost=3, powerBasisPoints=10000)
        actor = dict(id="caster", side="ally", position=cell(0), hp=8, maxHp=8, ap=3,
                     spiritHundredths=500, equipment=dict(slots={}), basicAttackAvailable=False,
                     battleSkillActions=dict(strong=skill, cheap=dict(skill, apCost=2)))
        ally = dict(id="ward", side="ally", position=cell(1), hp=5, maxHp=9, hpOffset=50)
        battle = dict(units=[actor, ally])
        before = deepcopy(battle)
        rule = dict(actionId="cheap", condition="ALLY_HP", hpPercent=50)
        expected = skill_choice(battle, actor, rule)
        self.assertEqual(expected[0], "cheap")
        self.assertEqual(escort_ai.healing_choice(battle, actor, [ally]), expected)
        self.assertEqual(decide(battle, actor, []), (expected, None))
        self.assertEqual(battle, before)

        ally["hpOffset"] = 49
        self.assertIsNone(skill_choice(battle, actor, rule))
        self.assertIsNone(escort_ai.healing_choice(battle, actor, [ally]))
        self.assertEqual(decide(battle, actor, []), ("END_TURN", None))
