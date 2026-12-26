"""같은 엔진 설치본에서 입력 정책을 바꿔도 이전 호출의 상태가 남지 않는지 확인한다."""

from fractions import Fraction
from unittest import TestCase
from unittest.mock import patch

from slime_engine.costs import GrowthCurve, cumulative_growth_cost, growth_cost
from slime_engine.escort import DamageCaps, guard_risks
from slime_engine.field_encounter import exploration_chance, exploration_range, scouting_range
from slime_engine.production import MaterialScore, QualitySlot, production_quality
from slime_engine.recovery import recovery_window
from slime_engine.targeting import SkillTarget, preferred_skill_target

from app.domain import battle_priorities, player_precision
from app.domain.player_precision import GROWTH_COST_DIVISOR
from app.postgres_game_observation import cumulative
from app.postgres_game_tactics import skill_damage


class EnginePolicyInputTests(TestCase):
    def test_public_ledger_declares_both_action_costs(self):
        from app.item_catalog import catalog
        from app.domain.action_points import battle_action_costs

        rules = catalog()
        prices = battle_action_costs(rules)
        for field in ("basicAttackApCost", "guardApCost"):
            self.assertEqual(prices[field], rules["actionPoints"][field])

    def test_public_recovery_policy_is_saved_on_terrain_battles(self):
        from app.item_catalog import catalog
        from app.postgres_game_movement import initialize_movement

        rules = catalog()
        settings = rules["actionPoints"]
        battle = dict(battlefield=dict(apCosts={}))
        initialize_movement(battle, catalog=rules)
        self.assertEqual(battle["recoveryBasisPoints"], settings["recoveryBasisPoints"])
        self.assertEqual(battle["apRecoveryPolicyVersion"], 2 if settings["carryOverAp"] else 1)
        legacy = dict(battlefield={})
        initialize_movement(legacy, catalog=rules)
        self.assertEqual(legacy, dict(battlefield={}))

    def test_growth_cost_and_scouting_share_the_same_curve(self):
        for divisor, next_cost in [(4, 25), (5, 20)]:
            self.assertEqual(growth_cost(9, divisor=divisor), next_cost)
            total = sum(growth_cost(index, divisor=divisor) for index in range(10))
            self.assertEqual(cumulative_growth_cost(10, divisor=divisor), total)
        self.assertEqual(cumulative(10), cumulative_growth_cost(10, divisor=GROWTH_COST_DIVISOR))

    def test_linear_growth_changes_payment_and_scouting_together(self):
        with patch.object(player_precision, "GROWTH_CURVE", GrowthCurve.LINEAR):
            self.assertEqual(player_precision.growth_cost(9), 10)
            self.assertEqual(cumulative(10), 55)

    def test_level_table_changes_the_range_at_the_inclusive_boundary(self):
        for unlock, expected in [(3, 6), (4, 2)]:
            rows = [dict(minimumLevel=1, tiles=2), dict(minimumLevel=unlock, tiles=6)]
            self.assertEqual(scouting_range(3, rows), expected)

    def test_skill_scaling_and_target_priority_come_from_the_caller(self):
        actor = dict(attack=12)
        target = dict(defense=2)
        for rate, expected in [(10000, 10), (15000, 16)]:
            action = dict(effect="physical_damage", powerBasisPoints=rate)
            self.assertEqual(skill_damage(actor, action, target, 1), expected)
        near, far = dict(id="near"), dict(id="far")
        for priority, expected in [(1, near), (0, far)]:
            options = [SkillTarget(near, 1, 1), SkillTarget(far, 2, priority)]
            self.assertIs(preferred_skill_target(options, order=battle_priorities.skill_target), expected)

    def test_monster_order_can_prioritize_price_without_changing_damage(self):
        from app.postgres_game_monsters import attack_choice

        actor = dict(position=dict(column=0, row=0), ap=4, attack=4, basicAttackAvailable=True, range=[1, 1])
        target = dict(position=dict(column=1, row=0), hp=4, defense=0)
        light = dict(apCost=2, minimumRange=1, maximumRange=1, effect="physical_damage",
                     powerBasisPoints=7500, drainBasisPoints=0)
        skills = dict(light=light)
        with patch.object(battle_priorities, "monster_attack", lambda option, excess: (option.ap_cost,)):
            self.assertEqual(attack_choice({}, actor, target, skills).action_id, "light")
        self.assertEqual(attack_choice({}, actor, target, skills).action, "ATTACK")
        target.update(hpOffset=1)
        self.assertEqual(attack_choice({}, actor, target, skills).action_id, "light")

    def test_skill_target_and_recovery_orders_are_independent(self):
        from app.postgres_game_tactics import automatic_healing, skill_choice

        skills = dict(heal=dict(apCost=2, minimumRange=1, maximumRange=2, effect="healing", powerBasisPoints=10000))
        actor = dict(position=dict(column=0, row=0), side="ally", ap=3, spiritHundredths=500,
                     battleSkillActions=skills)
        near = dict(id="near", position=dict(column=1, row=0), side="ally", hp=5, maxHp=10)
        far = dict(id="far", position=dict(column=2, row=0), side="ally", hp=1, maxHp=4)
        allies = [near, far]
        battle = dict(units=allies)
        rule = dict(actionId="heal", condition="ALWAYS")
        self.assertIs(skill_choice(battle, actor, rule)[2], far)
        with patch.object(battle_priorities, "skill_target", lambda candidate: (candidate.steps,)):
            self.assertIs(skill_choice(battle, actor, rule)[2], near)
        with patch.object(battle_priorities, "recovery", lambda choice, amount: (amount,)):
            self.assertIs(automatic_healing(battle, actor, allies, skills)[2], far)
        self.assertIs(automatic_healing(battle, actor, allies, skills)[2], near)

    def test_exploration_caps_and_guard_damage_distribution(self):
        for distance, chance in [(2, 50), (6, 80)]:
            policy = dict(maximumRange=distance, baseSuccessPercent=40,
                          levelSuccessBonus=10, maximumSuccessPercent=chance)
            self.assertEqual(exploration_range(5, policy), distance)
            self.assertEqual(exploration_chance(5, policy), chance)
        attacks = [DamageCaps(direct=1, intercepted=4)]
        for randomized, expected in [(False, 1), (True, Fraction(1, 2))]:
            risk = guard_risks(attacks, hp_hundredths=300, randomized=randomized)
            self.assertEqual(risk.direct.knockout, 0)
            self.assertEqual(risk.protecting.knockout, expected)

    def test_slot_weight_and_recovery_deadline_are_inputs(self):
        for weight, expected in [(1, 2), (3, Fraction(5, 2))]:
            slots = [QualitySlot(1, [MaterialScore(1, 1)]), QualitySlot(weight, [MaterialScore(1, 3)])]
            self.assertEqual(production_quality(slots), expected)
        self.assertEqual(recovery_window(0, 180, deadline=119), (1, 60))
        self.assertEqual(recovery_window(0, 180, deadline=120), (2, 120))

    def test_growth_quotes_use_starting_levels_and_selected_curve(self):
        from app.postgres_game_progression import growth_quotes

        data = dict(attributes=dict(body=13, intellect=1, spirit=1), skills=dict(literacy=11),
                    attributeGrowthBaselines=dict(body=4, intellect=1, spirit=1),
                    skillGrowthBaselines=dict(literacy=2))
        for curve, cost in [(GrowthCurve.QUADRATIC, "25"), (GrowthCurve.LINEAR, "10")]:
            with patch.object(player_precision, "GROWTH_CURVE", curve):
                quotes = growth_quotes(data)
                self.assertEqual(quotes["attributes"], dict(count=9, cost=cost))
                self.assertEqual(quotes["skills"]["literacy"], quotes["attributes"])

    def test_exploration_display_uses_command_policy(self):
        from app import postgres_game_observation as observation

        policy = dict(observation.rules()[0], baseRange=2, rangePerLevel=2, maximumRange=7)
        with patch.object(observation, "rules", return_value=(policy,)):
            options = observation.exploration_options(dict(mineral_exploration=2))["options"]
            self.assertEqual(options["mineral"]["range"], 6)
            self.assertEqual(options["treasure"]["range"], 0)

    def test_zero_exploration_range_is_not_a_missing_skill(self):
        from app import postgres_game_observation as observation

        policy = dict(observation.rules()[0], baseRange=0, rangePerLevel=0)
        with patch.object(observation, "rules", return_value=(policy,)):
            options = observation.exploration_options(dict(mineral_exploration=1))["options"]
            self.assertEqual(options["mineral"]["range"], 0)
            self.assertTrue(options["mineral"]["skillAvailable"])
            self.assertFalse(options["treasure"]["skillAvailable"])

    def test_scouting_display_uses_longest_unlocked_range_without_exposing_odds(self):
        from app import postgres_game_observation as observation

        rows = [dict(minimumLevel=3, tiles=6), dict(minimumLevel=1, tiles=2)]
        policy = dict(observation.rules()[1], ranges=rows, fpCost=4, literacyRequired=3)
        with patch.object(observation, "rules", return_value=(None, policy)):
            self.assertEqual(observation.scouting_options({})["range"], 0)
            self.assertEqual(observation.scouting_options(dict(scouting=2))["range"], 2)
            view = observation.scouting_options(dict(scouting=3))
            self.assertEqual(view, dict(minimumUseLevel=1, literacyRequired=3, fpCost=4,
                                        range=6, ranges=rows))
            view["ranges"][0]["tiles"] = 99
            self.assertEqual(observation.scouting_options(dict(scouting=3))["range"], 6)
