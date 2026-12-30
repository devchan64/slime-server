"""기존 저장 전투와 새 행동의 참가자 응답 계약."""
from copy import deepcopy
import json
from unittest import TestCase
from uuid import uuid4

from app.postgres_game_battle_view import basic_options, skill_options
from app.postgres_game_battle_view import action_log, attach_final_action, client_field, restore_result
from app.postgres_game_combat import player_auto_step, public_battle, record_action, turn
from app.postgres_game_encounter import Action
from app.rule_errors import RuleError
from app.postgres_game_movement import path_to


class BattleViewTests(TestCase):
    def setUp(self):
        self.actor = dict(id="hero", side="ally", position=dict(column=1, row=0),
                          hp=8, maxHp=10, ap=5, maxAp=5, attack=4, defense=1, range=[1, 1])
        enemy = dict(id="enemy", side="enemy", position=dict(column=2, row=0),
                     hp=10, maxHp=10, attack=3, defense=1, range=[1, 1], appearance="slime")
        board = dict(id="sample", columns=3, rows=2, elevations=[[0]*3]*2, blocked=[],
                     tiles=[["grass"]*3]*2, apCosts={"grass":dict(baseCost=1, extraCost=0,
                                                                  extraChanceBasisPoints=0)})
        self.saved = dict(id=str(uuid4()), status="ACTIVE", participants=["hero"], turnId=4,
                          version=8, monsterId="story:sample", storySceneId="sample",
                          units=[self.actor, enemy], battlefield=board,
                          movementRandom=dict(seed="private", counter=0))

    def test_automatic_approach_reserves_attack_cost_after_movement(self):
        from app.postgres_game_monsters import decide

        self.actor.update(position=dict(column=0, row=0))
        enemy = self.saved["units"][1]
        enemy.update(maxAp=5, basicAttackAvailable=True, battleSkillActions={})
        grass = self.saved["battlefield"]["apCosts"]["grass"]
        self.saved.update(apRecoveryPolicyVersion=2, recoveryBasisPoints=0, basicAttackApCost=3)
        for ap, chance, expected in [(3, 0, "END_TURN"), (4, 0, "MOVE"), (4, 10000, "END_TURN"),
                                     (4, 9999, "MOVE"), (5, 10000, "MOVE")]:
            grass.update(extraCost=1, extraChanceBasisPoints=chance)
            self.actor.update(ap=ap)
            enemy.update(ap=ap)
            before = deepcopy(self.saved)
            self.assertEqual(player_auto_step(self.saved)["type"], expected)
            self.assertEqual(decide(self.saved, enemy, [self.actor])[0], expected)
            self.assertEqual(self.saved, before)

        self.actor.update(ap=2, automaticPattern=dict(version=1, rules=[dict(condition="ALWAYS", action="APPROACH")]))
        self.assertEqual(player_auto_step(self.saved)["type"], "MOVE")

    def test_monster_keeps_cheaper_attack_at_same_range(self):
        from app.postgres_game_monsters import decide

        self.saved.update(apRecoveryPolicyVersion=1, recoveryBasisPoints=2000)
        self.actor.update(position=dict(column=0, row=0))
        enemy = self.saved["units"][1]
        skill = dict(effect="physical_damage", apCost=2, minimumRange=1, maximumRange=1)
        enemy.update(ap=3, maxAp=5, basicAttackAvailable=True, battleSkillActions=dict(cut=skill))
        self.assertEqual(decide(self.saved, enemy, [self.actor])[0], "MOVE")
        skill.update(apCost=3)
        self.assertEqual(decide(self.saved, enemy, [self.actor])[0], "END_TURN")

    def test_automatic_approach_needs_a_reachable_attack_budget(self):
        from app.postgres_game_monsters import decide

        self.actor.update(ap=2, position=dict(column=0, row=0))
        enemy = self.saved["units"][1]
        enemy.update(ap=2, maxAp=5, basicAttackAvailable=True, battleSkillActions={})
        self.saved.update(basicAttackApCost=4)
        for version, rate, expected in [(1, 4000, "END_TURN"), (1, 8000, "MOVE"),
                                        (2, 2000, "MOVE"), (2, 1999, "END_TURN")]:
            self.saved.update(apRecoveryPolicyVersion=version, recoveryBasisPoints=rate)
            before = deepcopy(self.saved)
            self.assertEqual(decide(self.saved, enemy, [self.actor])[0], expected)
            self.assertEqual(player_auto_step(self.saved)["type"], expected)
            self.assertEqual(self.saved, before)

    def test_monster_plans_with_affordable_attacks_before_future_melee(self):
        from app.postgres_game_monsters import decide

        self.saved.update(basicAttackApCost=4)
        monster = self.saved["units"][1]
        ranged = dict(skillId="sample", effect="physical_damage", apCost=2, requiredEquipment=None,
                      minimumRange=2, maximumRange=2, powerBasisPoints=10000, drainBasisPoints=0)
        monster.update(ap=3, maxAp=4, basicAttackAvailable=True, equipment=dict(slots={}),
                       battleSkillActions=dict(shot=ranged))
        far = dict(self.actor, id="other", position=dict(column=0, row=0))
        self.saved["units"].append(far)
        before = deepcopy(self.saved)
        choice, victim = decide(self.saved, monster, [self.actor, far])
        self.assertEqual(choice, ("shot", ranged, far))
        self.assertIs(victim, far)
        self.assertEqual(self.saved, before)

        self.saved["units"].remove(self.actor)
        monster.update(battleSkillActions={})
        self.assertEqual(decide(self.saved, monster, [far])[0], "MOVE")
        monster.update(maxAp=3)
        self.assertEqual(decide(self.saved, monster, [far]), ("END_TURN", None))

    def test_saved_attack_cost_drives_preview_automatic_choice_and_charge(self):
        from app.domain.action_points import battle_action_costs

        prices = dict(basicAttackApCost=4, guardApCost=2)
        self.saved.update(battle_action_costs(dict(actionPoints=prices)))
        prices.update(basicAttackApCost=1)
        tactics = public_battle(self.saved, "hero")["tactics"]
        self.assertEqual(tactics["attacks"][0]["apCost"], 4)
        self.assertNotIn("actualTargetId", tactics["attacks"][0])
        arrival = next(move for move in tactics["moves"] if move["position"] == dict(column=2, row=1))
        self.assertEqual(arrival["apAfter"], 3)
        self.assertEqual(arrival["attacks"], [])
        action = Action(battleId=self.saved["id"], turnId=4, type="ATTACK", targetId="enemy", endTurn=False)
        self.actor.update(ap=3, guard=True)
        before = deepcopy(self.saved)
        self.assertEqual(player_auto_step(self.saved)["type"], "END_TURN")
        with self.assertRaises(RuleError) as denied:
            turn(self.saved, action, {})
        self.assertEqual(denied.exception.code, "INSUFFICIENT_AP")
        self.assertEqual(self.saved, before)
        self.actor.update(ap=5)
        self.assertEqual(player_auto_step(self.saved)["type"], "ATTACK")
        turn(self.saved, action, {"hp": 8})
        self.assertEqual(self.actor["ap"], 1)
        self.assertEqual(action_log(self.saved)[-1]["apCost"], 4)

    def test_world_stance_first_action_and_actual_damage(self):
        from app.domain import battle_stance
        action = Action(battleId=self.saved["id"], turnId=4, type="STANCE", actionId="offense")
        with self.assertRaises(RuleError):
            turn(self.saved, action, {})
        self.saved.pop("storySceneId")
        self.saved.update(worldFinishes={}, monsterInstanceId="spawn")
        self.actor.update(attack=7, ap=4)
        before = deepcopy(self.saved)
        tactics = public_battle(self.saved, "hero")["tactics"]
        offense, defense = tactics["stanceOptions"]
        self.assertEqual((offense["apAfter"], offense["preserveAttacks"], defense["incoming"]), (3, [], 80))
        self.assertEqual(before, self.saved)
        for invalid in ("neutral", "other"):
            with self.assertRaises(RuleError):
                turn(self.saved, action.model_copy(update=dict(actionId=invalid)), {})
            self.assertEqual(before, self.saved)
        self.assertIsNone(turn(self.saved, action, dict(hp=8)))
        self.assertEqual((self.actor["ap"], self.actor["stance"], self.saved["turnId"]), (3, "offense", 4))
        self.assertEqual(public_battle(self.saved, "hero")["tactics"]["stanceOptions"], [])
        after = deepcopy(self.saved)
        with self.assertRaises(RuleError):
            turn(self.saved, action.model_copy(update=dict(actionId="defense")), {})
        self.assertEqual(after, self.saved)
        hit = Action(battleId=self.saved["id"], turnId=4, type="ATTACK", targetId="enemy")
        turn(self.saved, hit, dict(hp=8))
        self.assertEqual(self.saved["units"][1]["hp"], 10 - offense["attacks"][0]["damage"])
        self.assertEqual(self.actor["stance"], "offense")
        self.actor.update(ap=1)
        turn(self.saved, Action(battleId=self.saved["id"], turnId=5, type="STANCE", actionId="neutral"), {})
        self.assertEqual((self.actor["ap"], self.saved["turnId"], self.actor["stance"]), (0, 5, "neutral"))
        for maximum, expected in ((0, 0), (1, 2), (3, 4), (5, 6), (10, 11)):
            self.assertEqual(battle_stance.basic_damage({}, dict(stance="offense"), maximum), expected)
        self.assertEqual(battle_stance.basic_damage(dict(stance="offense"), dict(stance="defense"), 10), 9)
        self.assertEqual(battle_stance.basic_damage(dict(stance="offense"), dict(stance="defense"), 10, preserve=True), 7)

    def test_preserve_strike_requires_world_and_only_changes_killing_blow(self):
        from app.domain import world_drops
        action = Action(battleId=self.saved["id"], turnId=4, type="ATTACK", targetId="enemy",
                        actionId="preserve_strike", endTurn=False)
        with self.assertRaises(RuleError):
            turn(self.saved, action, {})
        self.saved.pop("storySceneId")
        self.saved.update(monsterInstanceId="spawn", drops=dict(materials=[dict(chanceBasisPoints=1)]))
        enemy = self.saved["units"][1]
        self.actor.update(ap=3)
        world_drops.freeze(self.saved, dict(skillId="monster_dissection"), [("hero", "hero", {})])
        before = deepcopy(self.saved)
        view = public_battle(self.saved, "hero")["tactics"]["preserveStrike"]
        self.assertTrue(view["insufficientAp"])
        self.assertFalse(view["maximumTooLow"])
        self.assertFalse(view["learned"])
        self.assertEqual(view["targets"], [])
        with self.assertRaises(RuleError):
            turn(self.saved, action, {})
        self.assertEqual(before, self.saved)
        self.actor.update(ap=5)
        for excluded in (dict(mapId="meadow", monsterId="meadow-strong"), dict(drops=dict(materials=[]))):
            blocked = dict(self.saved, **excluded)
            self.assertNotIn("preserveStrike", public_battle(blocked, "hero")["tactics"])
            with self.assertRaises(RuleError):
                turn(blocked, action, {})
        tactics = public_battle(self.saved, "hero")["tactics"]
        option = tactics["preserveStrike"]
        self.assertEqual((option["apCost"], option["preservation"]), (4, "normal"))
        damage = option["targets"][0]["damage"]
        self.assertEqual(damage, max(1, tactics["attacks"][0]["damage"] * 4 // 5))
        lethal = deepcopy(self.saved)
        turn(self.saved, action, {"hp": 8})
        self.assertEqual((self.actor["ap"], enemy["hp"]), (1, 10 - damage))
        self.assertEqual(self.saved["worldFinishes"], {})
        for level, quality in ((0, "normal"), (1, "intact"), (4, "intact")):
            battle = deepcopy(lethal)
            battle["units"][1].update(hp=1)
            data = dict(skills=dict(monster_dissection=level))
            world_drops.freeze(battle, dict(skillId="monster_dissection"), [("hero", "hero", data)])
            self.assertEqual(turn(battle, action, {"hp": 8}), "WIN")
            self.assertEqual(world_drops.condition(battle, battle["units"][1]), quality)

    def test_battle_prices_default_only_for_absent_fields(self):
        from app.domain.action_points import battle_action_costs

        self.assertEqual(battle_action_costs({}), dict(basicAttackApCost=3, guardApCost=1))
        for price in (True, None, 0, -1, 2.5, "3"):
            with self.assertRaises(ValueError):
                battle_action_costs(dict(actionPoints=dict(basicAttackApCost=price)))
            self.saved.update(basicAttackApCost=price)
            with self.assertRaises(ValueError):
                player_auto_step(self.saved)

    def test_disabled_basic_attack_preserves_skills_and_rejects_commands_before_changes(self):
        skill = dict(skillId="sample", effect="physical_damage", apCost=1, requiredEquipment=None,
                     minimumRange=1, maximumRange=1, powerBasisPoints=15000)
        self.actor.update(basicAttackAvailable=False, guard=True, ap=2,
                          equipment=dict(slots={}), battleSkillActions=dict(sample=skill))
        tactics = public_battle(self.saved, "hero")["tactics"]
        self.assertNotIn("attackBlocker", tactics)
        self.assertEqual(tactics["skillActions"][0]["targets"][0]["targetId"], "enemy")
        self.actor.update(ap=5)
        tactics = public_battle(self.saved, "hero")["tactics"]
        self.assertEqual(tactics["attacks"], [])
        self.assertEqual(tactics["attackRange"], [])
        self.assertTrue(tactics["moves"])
        self.assertFalse(any(move["attacks"] or move["attackRange"] for move in tactics["moves"]))
        self.assertEqual(player_auto_step(self.saved)["type"], "END_TURN")
        self.actor.update(automaticPattern=dict(version=1, rules=[dict(condition="ALWAYS", action="ATTACK")]))
        before = deepcopy(self.saved)
        self.assertEqual(player_auto_step(self.saved)["type"], "END_TURN")
        action = Action(battleId=self.saved["id"], turnId=4, type="ATTACK", targetId="enemy")
        with self.assertRaises(RuleError) as denied:
            turn(self.saved, action, {})
        self.assertEqual(denied.exception.code, "INVALID_ATTACK")
        self.assertEqual(self.saved, before)

    def test_healing_preview_reports_effective_hundredths_before_execution(self):
        from app.domain.battle_stats import exact_hp

        heal = dict(skillId="healing_magic", effect="healing", minimumRange=0, maximumRange=1,
                    apCost=2, powerBasisPoints=10000)
        self.actor.update(hp=9, hpOffset=25, spiritHundredths=400, battleSkillActions=dict(heal=heal))
        before = exact_hp(self.actor)
        skill, = public_battle(self.saved, "hero")["tactics"]["skillActions"]
        option, = skill["targets"]
        self.assertEqual(option, dict(targetId="hero", damage=0, healing=400, effectiveHealingHundredths=125))
        self.assertEqual(exact_hp(self.actor), before)
        command = Action(battleId=self.saved["id"], turnId=4, type="SKILL", actionId="heal",
                         targetId="hero", endTurn=False)
        turn(self.saved, command, dict(hp=9))
        self.assertEqual(exact_hp(self.actor) - before, option["effectiveHealingHundredths"])

    def test_saved_defense_rate_survives_catalog_changes_and_matches_damage(self):
        from unittest.mock import patch
        from app import postgres_game_achievements as achievements, postgres_game_tactics as tactics

        action = dict(skillId="sample", name="샘플", status="confirmed", requiredLevel=1,
                      effect="physical_damage", apCost=1, powerBasisPoints=10000, drainBasisPoints=0,
                      minimumRange=1, maximumRange=1, requiresFeedingAnatomy=False, defenseBasisPoints=2500)
        rules = dict(actions=dict(cut=action), actionPoints=dict(weightGramsPerAp=10000))
        data = dict(attributes=dict(body=5), skills=dict(sample=1), battleSkillLoadout=["sample"])
        self.actor.update(attack=10, equipment=dict(slots={}))
        self.saved["units"][1].update(defense=8)
        with patch.object(tactics, "catalog", return_value=rules):
            tactics.capture_tactics(self.actor, data)
        action.update(defenseBasisPoints=0)
        self.assertEqual(self.actor["battleSkillActions"]["cut"]["defenseBasisPoints"], 2500)
        spec = dict(name="샘플", description="설명", english={})
        with patch.object(achievements, "skills", return_value=dict(sample=spec)), \
                patch.object(achievements, "catalog", return_value=rules):
            self.assertEqual(achievements.skill_definitions()["sample"]["actions"][0]["defenseBasisPoints"], 0)
            del action["defenseBasisPoints"]
            self.assertEqual(achievements.skill_definitions()["sample"]["actions"][0]["defenseBasisPoints"], 10000)
        preview, = public_battle(self.saved, "hero")["tactics"]["skillActions"]
        self.assertEqual(preview["defenseBasisPoints"], 2500)
        self.assertEqual(preview["targets"][0]["damage"], 8)
        command = Action(battleId=self.saved["id"], turnId=4, type="SKILL", actionId="cut",
                         targetId="enemy", endTurn=False)
        turn(self.saved, command, dict(hp=8))
        self.assertEqual(self.saved["units"][1]["hp"], 2)

    def test_basic_attack_checks_range_on_ward_and_damage_on_guard(self):
        self.actor.update(attack=10)
        ward = self.saved["units"][1]
        guard = dict(ward, id="guard", position=dict(column=2, row=1), protectingId="enemy", defense=2, guard=True)
        ward.update(protectedById="guard")
        self.saved["units"].append(guard)
        before = deepcopy(self.saved)
        option, = public_battle(self.saved, "hero")["tactics"]["attacks"]
        self.assertEqual(self.saved, before)
        self.assertEqual((option["targetId"], option["actualTargetId"], option["damage"]), ("enemy", "guard", 3))
        action = Action(battleId=self.saved["id"], turnId=4, type="ATTACK", targetId="enemy", endTurn=False)
        turn(self.saved, action, {"hp": 8})
        self.assertEqual((ward["hp"], guard["hp"]), (10, 7))
        self.assertEqual(action_log(self.saved)[-1]["targetId"], "guard")

    def test_turn_start_preview_drops_expired_protection_only_for_a_new_round(self):
        protect = dict(skillId="escort_tactics", effect="protect", minimumRange=1, maximumRange=1, apCost=2)
        self.actor.update(guard=True, protectingId="partner", battleSkillActions=dict(protect=protect),
                          automaticPattern=dict(version=1, rules=[
                              dict(condition="ALWAYS", action="SKILL", actionId="protect", targetId="partner"),
                          ]))
        partner = dict(id="partner", side="ally", hp=7, maxHp=10, protectedById="hero",
                       position=dict(column=0, row=0))
        self.saved["units"].append(partner)
        for mode in (dict(continuingTurn=True), dict(roundStarted=True)):
            ongoing = self.saved | mode
            view = public_battle(ongoing, "hero")
            self.assertTrue(view["units"][0]["guard"])
            self.assertEqual(view["tactics"]["skillActions"][0]["targets"], [])
            self.assertEqual(player_auto_step(ongoing)["type"], "END_TURN")

        before = deepcopy(self.saved)
        view = public_battle(self.saved, "hero")
        self.assertFalse(view["units"][0]["guard"])
        self.assertNotIn("protectedById", view["units"][2])
        self.assertEqual(view["tactics"]["skillActions"][0]["targets"],
                         [dict(targetId="partner", damage=0, escortEffect="protect")])
        command = player_auto_step(self.saved)
        self.assertEqual(command, dict(type="SKILL", actionId="protect", targetId="partner"))
        self.assertEqual(self.saved, before)
        turn(self.saved, Action(battleId=self.saved["id"], turnId=4, endTurn=False, **command), dict(hp=8))
        self.assertEqual(self.actor["ap"], 3)
        self.assertEqual(partner["protectedById"], "hero")

    def test_rejected_actions_preserve_round_state_before_a_retry(self):
        from unittest.mock import patch
        from app import story_companions
        from app.application.battle_turn import perform

        self.saved.update(storySceneId="CS-GARAM-sample")
        self.enterContext(patch.object(story_companions, "encounter_party", return_value=[]))
        self.actor.update(guard=True, protectingId="partner", battleSkillActions=dict(
            cut=dict(skillId="sword", effect="physical_damage", apCost=2, minimumRange=1,
                     maximumRange=1, requiredEquipment="longsword")))
        self.saved["units"].append(dict(id="partner", hp=3, side="ally", protectedById="hero",
                                        position=dict(column=0, row=0)))
        cases = [
            (0, dict(type="MOVE", position=dict(column=1, row=1)), "INSUFFICIENT_AP"),
            (5, dict(type="MOVE", position=dict(column=2, row=0)), "UNREACHABLE"),
            (5, dict(type="ATTACK", targetId="partner"), "OUT_OF_RANGE"),
            (1, dict(type="SKILL", actionId="cut", targetId="enemy"), "INSUFFICIENT_AP"),
            (5, dict(type="SKILL", actionId="cut", targetId="enemy"), "SKILL_UNAVAILABLE"),
            (5, dict(type="SKILL", actionId="missing", targetId="enemy"), "SKILL_UNAVAILABLE"),
        ]
        for ap, command, error in cases:
            with self.subTest(command=command, ap=ap):
                battle = deepcopy(self.saved)
                battle["units"][0]["ap"] = ap
                before = deepcopy(battle)
                action = Action(battleId=battle["id"], turnId=4, **command)
                with self.assertRaises(RuleError) as denied:
                    perform(None, dict(data=dict(hp=8)), None, None, battle, action, 0)
                self.assertEqual(denied.exception.code, error)
                self.assertEqual(battle, before)

                if ap == 5:
                    retry = Action(battleId=battle["id"], turnId=4, type="MOVE", endTurn=False,
                                   position=dict(column=1, row=1))
                    turn(battle, retry, dict(hp=8))
                    self.assertEqual(battle["units"][0]["ap"], 4)
                    self.assertTrue(battle["storyPartyResolved"])
                    self.assertNotIn("protectingId", battle["units"][0])
                    self.assertEqual(len(battle["spectatorActions"]), 1)

    def test_guard_checks_saved_price_before_clearing_links_or_recording_actions(self):
        self.saved.update(guardApCost=2, participants=["hero", "partner"], actorIndex=0)
        self.saved["units"].insert(1, dict(id="partner", side="ally", hp=3))
        self.actor.update(ap=1, protectingId="partner")
        action = Action(battleId=self.saved["id"], turnId=4, type="GUARD")
        before = deepcopy(self.saved)
        with self.assertRaises(RuleError) as denied:
            turn(self.saved, action, {})
        self.assertEqual(denied.exception.code, "INSUFFICIENT_AP")
        self.assertEqual(self.saved, before)

        self.actor.update(ap=2)
        turn(self.saved, action, {})
        self.assertTrue(self.actor["guard"])
        self.assertEqual(self.actor["ap"], 0)
        self.assertEqual(self.saved["actorIndex"], 1)
        log = action_log(self.saved)[-1]
        self.assertEqual((log["apCost"], log["apAfter"]), (2, 0))

    def test_saved_recovery_rate_matches_preview_after_catalog_change(self):
        from app.postgres_game_movement import initialize_movement
        from app.postgres_game_tactics import recover_ap

        for carry, version, expected in [(True, 2, 1), (False, 1, 3)]:
            rules = dict(carryOverAp=carry, recoveryBasisPoints=8000)
            initialize_movement(self.saved, catalog=dict(actionPoints=rules))
            rules.update(carryOverAp=not carry, recoveryBasisPoints=0)
            self.actor.update(ap=-2, nextTurnApRecoveryPenalty=1)
            before = deepcopy(self.saved)
            view = public_battle(self.saved, "hero")
            self.assertEqual(view["apRecoveryPolicyVersion"], version)
            self.assertEqual(view["units"][0]["nextTurnAp"], expected)
            self.assertEqual(self.saved, before)
            recover_ap(self.actor, self.saved)
            self.assertEqual(self.actor["ap"], expected)
            self.assertNotIn("nextTurnApRecoveryPenalty", self.actor)

    def test_invalid_recovery_does_not_replace_random_state_or_consume_penalty(self):
        from app.postgres_game_movement import initialize_movement
        from app.postgres_game_tactics import recover_ap

        before = deepcopy(self.saved)
        for rules in [dict(carryOverAp=1), dict(recoveryBasisPoints=True), dict(recoveryBasisPoints=10001)]:
            with self.assertRaises(ValueError):
                initialize_movement(self.saved, catalog=dict(actionPoints=rules))
            self.assertEqual(self.saved, before)
        self.actor.update(nextTurnApRecoveryPenalty=1)
        with self.assertRaises(ValueError):
            recover_ap(self.actor, dict(apRecoveryPolicyVersion=2, recoveryBasisPoints=-1))
        self.assertEqual(self.actor["nextTurnApRecoveryPenalty"], 1)
        self.assertEqual(self.actor["ap"], 5)

    def test_preview_and_recovery_share_balance_cap_and_one_time_penalty(self):
        from app.postgres_game_tactics import recover_ap

        self.saved.update(guardApCost=2)
        for version, balance, penalty, expected in [(1, 1, 1, 4), (2, -2, 1, -1), (2, 4, 0, 5)]:
            self.saved.update(apRecoveryPolicyVersion=version)
            self.actor.update(ap=balance, nextTurnApRecoveryPenalty=penalty)
            before = deepcopy(self.saved)
            view = public_battle(self.saved, "hero")
            self.assertEqual(view["tactics"]["guardApCost"], 2)
            self.assertEqual(view["tactics"]["basicAttackApCost"], 3)
            self.assertEqual(view["units"][0]["nextTurnAp"], expected)
            self.assertEqual(self.saved, before)
            recover_ap(self.actor, self.saved)
            self.assertEqual(self.actor["ap"], expected)
            self.assertNotIn("nextTurnApRecoveryPenalty", self.actor)

    def test_movement_log_keeps_actual_cost_after_recovery(self):
        from app.postgres_game_combat import record_automatic_move

        self.actor.update(ap=2)
        self.saved["battlefield"]["apCosts"]["grass"].update(extraCost=2, extraChanceBasisPoints=10000)
        record_automatic_move(self.saved, self.actor, 0, dict(column=0, row=1))
        self.actor.update(ap=5)
        move = action_log(self.saved)[-1]
        self.assertTrue(move["movementStopped"])
        self.assertEqual((move["apCost"], move["apAfter"]), (3, -1))

    def test_invalid_saved_guard_price_does_not_apply_defense(self):
        for price in (True, 0, -1):
            self.saved.update(guardApCost=price)
            before = deepcopy(self.saved)
            action = Action(battleId=self.saved["id"], turnId=4, type="GUARD")
            with self.assertRaises(ValueError):
                turn(self.saved, action, {})
            self.assertEqual(self.saved, before)

    def test_previous_ap_battle_requires_one_point_to_guard(self):
        self.actor.update(ap=0)
        before = deepcopy(self.saved)
        action = Action(battleId=self.saved["id"], turnId=4, type="GUARD")
        with self.assertRaises(RuleError):
            turn(self.saved, action, {})
        self.assertEqual(self.saved, before)

    def test_damage_preview_preserves_random_state_and_legacy_fixed_hits(self):
        skill = dict(skillId="sample", effect="physical_damage", apCost=1, requiredEquipment=None,
                     minimumRange=1, maximumRange=1, powerBasisPoints=15000)
        self.actor.update(equipment=dict(slots={}), battleSkillActions=dict(sample=skill))
        for randomized in (False, True):
            if randomized:
                self.saved["damageRandom"] = dict(seed="sample", counter=7)
            before = deepcopy(self.saved)
            _, attacks = basic_options(self.saved, self.actor, self.actor["position"])
            targets = skill_options(self.saved, self.actor)[0]["targets"]
            for option, maximum in ((attacks[0], 3), (targets[0], 5)):
                self.assertEqual(option["damage"], maximum)
                self.assertEqual(option["minimumDamage"], 1 if randomized else maximum)
            self.assertEqual(self.saved, before)

    def test_monster_names_for_player_and_spectator(self):
        from app.postgres_game_spectating import public_view

        enemy = self.saved["units"][1]
        for species, ko, en in (("stone-crab", "돌껍질게", "Stone Crab"), ("slime", "슬라임", "Slime")):
            enemy.update(appearance=species)
            before = deepcopy(self.saved)
            for view in (public_battle(self.saved), public_view(self.saved, "가람", {})):
                self.assertEqual(view["units"][1]["name"], ko)
                self.assertEqual(view["units"][1]["nameTranslations"], dict(ko=ko, en=en))
            self.assertEqual(self.saved, before)
        enemy.update(appearance="spore-snail")
        for view in (public_battle(self.saved), public_view(self.saved, "가람", {})):
            self.assertEqual(view["units"][1]["monsterTypeId"], "spore-snail")
            self.assertEqual(view["units"][1]["appearance"], "beast")
        self.assertEqual(enemy["appearance"], "spore-snail")
        enemy.update(appearance="slime", nameTranslations=dict(ko="특별한 슬라임"))
        self.assertEqual(public_battle(self.saved)["units"][1]["nameTranslations"],
                         dict(ko="특별한 슬라임", en="Slime"))
        enemy.update(appearance="external", name="외부 샘플", nameTranslations={})
        self.assertEqual(public_battle(self.saved)["units"][1]["name"], "외부 샘플")

    def test_turn_order_does_not_renumber_saved_actions(self):
        from app.story_companions import companion_unit

        units = self.saved["units"]
        units.append(companion_unit("raon", dict(column=0, row=1), "defender"))
        units.append(companion_unit("mire", dict(column=1, row=1), "attacker"))
        record_action(self.saved, 2, "ATTACK", 1, damage=3)
        before = deepcopy(self.saved)
        view = public_battle(self.saved, "hero")
        self.assertEqual(view["order"], ["hero", "story:raon", "story:mire", "enemy"])
        self.assertEqual([u["id"] for u in view["units"]], [u["id"] for u in units])
        self.assertEqual((view["log"][0]["unitId"], view["log"][0]["targetId"]), ("story:raon", "enemy"))
        self.assertEqual(self.saved, before)
        self.saved["actorIndex"] = 1
        view = public_battle(self.saved, "hero")
        self.assertEqual(view["order"][view["index"]], "enemy")

    def test_resume_twice_without_mutating_saved_battle(self):
        before = deepcopy(self.saved)
        view = public_battle(self.saved, "hero", "가람")
        self.assertEqual(view, public_battle(self.saved, "hero", "가람"))
        self.assertEqual(self.saved, before)
        self.assertNotIn("private", json.dumps(view))
        self.assertEqual(view["field"]["id"], view["battlefield"]["id"])
        self.assertEqual(view["field"]["cells"], [
            dict(column=x, row=y, terrain="grass") for y in range(2) for x in range(3)
        ])
        self.assertEqual(view["storySceneId"], "sample")
        self.assertEqual(view["units"][0]["name"], "가람")
        self.assertEqual(view["order"][view["index"]], "hero")
        self.assertEqual(view["log"], [])
        self.assertEqual(view["rulesVersion"], "1.4.0")
        self.assertEqual(view["tactics"]["attacks"][0]["targetId"], "enemy")
        self.assertTrue(view["tactics"]["moves"])
        for option in view["tactics"]["moves"]:
            self.assertEqual(option["path"], path_to(self.saved, self.actor, option["position"]))

    def test_confirmed_walk_survives_save_and_log_rotation(self):
        for _ in range(50):
            record_action(self.saved, 0, "END_TURN")
        dest = dict(column=0, row=1)
        action = Action(battleId=self.saved["id"], turnId=4, type="MOVE", position=dest, endTurn=False)
        turn(self.saved, action, dict(hp=8))
        view = public_battle(json.loads(json.dumps(self.saved)), "hero")
        self.assertEqual((len(view["log"]), view["logOffset"]), (50, 1))
        event = view["log"][-1]
        self.assertEqual(event["origin"], dict(column=1, row=0))
        self.assertEqual(event["position"], dest)
        self.assertEqual(event["path"][-1], dest)
        self.assertCountEqual(event["pathFacings"], ["column_negative", "row_positive"])
        self.assertEqual(view["units"][0]["facing"], event["pathFacings"][-1])
        self.assertFalse(event["movementStopped"])

    def test_automatic_enemy_move_has_direction_without_ap(self):
        from app.postgres_game_combat import automatic_turn
        self.actor["position"] = dict(column=0, row=0)
        enemy = self.saved["units"][1]
        automatic_turn(self.saved, enemy, [self.actor])
        event = action_log(self.saved)[-1]
        self.assertEqual(event["unitId"], "enemy")
        self.assertEqual(event["path"], [dict(column=1, row=0)])
        self.assertEqual(event["pathFacings"], ["column_negative"])
        self.assertEqual(enemy["facing"], "column_negative")

    def test_old_move_is_not_reconstructed(self):
        record_action(self.saved, 0, "MOVE")
        self.assertNotIn("path", action_log(self.saved)[0])

    def test_surface_coordinates_and_links(self):
        board = self.saved["battlefield"]
        bridge = [dict(column=x, row=0) for x in range(3)]
        rock = dict(column=2, row=1)
        board.update(tiles=[["grass", "road", "mud"], ["stone", "grass", "boulder"]],
                     elevations=[[2, 2, 2], [0, 1, 2]], blocked=[rock], bridges=[bridge],
                     ramps=[dict(start=dict(column=0, row=1), end=bridge[0])])
        field = client_field(board)
        cells = {(c["column"], c["row"]): c["terrain"] for c in field["cells"]}
        self.assertEqual(cells, {(x, y): tile for y, row in enumerate(board["tiles"])
                                 for x, tile in enumerate(row)})
        for key in ("blocked", "ramps", "elevations"):
            self.assertEqual(field[key], board[key])
        self.assertEqual(field["bridges"], [
            dict(id="bridge-0", start=bridge[0], end=bridge[-1], elevation=2, material="timber")
        ])
        self.assertEqual(client_field(field), field)

    def test_preview_and_auto_attack_prefer_enemy_beyond_minimum_range(self):
        from app.postgres_game_combat import in_range, player_auto_step

        self.actor["range"] = [2, 2]
        close = self.saved["units"][1]
        far = dict(close, id="far", position=dict(column=0, row=1, label="marked"))
        self.saved["units"].append(far)
        before = deepcopy(self.saved)
        self.assertFalse(in_range(self.actor, self.actor["position"], close))
        self.assertTrue(in_range(self.actor, self.actor["position"], far))
        options = public_battle(self.saved, "hero")["tactics"]["attacks"]
        self.assertEqual([(a["targetId"], a["apCost"]) for a in options], [("far", 3)])
        self.assertEqual(player_auto_step(self.saved), dict(type="ATTACK", targetId="far"))
        self.assertEqual(self.saved, before)

    def test_follow_up_attack_uses_both_movement_cost_limits(self):
        from app.postgres_game_battle_view import player_tactics

        dest = dict(column=2, row=1)
        options = [dict(position=dest, minimumApCost=2, maximumApCost=4, expectedApCost=3)]
        arrivals = [(30000, dest, ((1, 1), (2, 1)))]
        for ap, guaranteed, conditional in ((7, True, False), (5, False, True), (4, False, False)):
            with self.subTest(ap=ap):
                self.actor["ap"] = ap
                tactics = player_tactics(self.saved, self.actor, "hero", options, arrivals=arrivals)
                move, = tactics["moves"]
                self.assertEqual(bool(move["attacks"]), guaranteed)
                self.assertEqual(bool(move.get("conditionalAttacks")), conditional)

    def test_unreachable_arrival_has_no_phantom_balance_or_attack_range(self):
        from app.postgres_game_movement import move

        board = self.saved["battlefield"]
        board["tiles"][1][1] = "hill"
        board["apCosts"]["hill"] = dict(baseCost=1, extraCost=2, extraChanceBasisPoints=10000)
        self.actor.update(ap=3)
        before = deepcopy(self.saved)
        view = public_battle(self.saved, "hero")
        self.assertEqual(before, self.saved)
        dest = dict(column=2, row=1)
        for choices in (view["movementOptions"], view["tactics"]["moves"]):
            option = next(item for item in choices if item["position"] == dest)
            self.assertEqual(option["maxReachableSteps"], 1)
        self.assertNotIn("apAfter", option)
        self.assertEqual((option["attackRange"], option["attacks"]), ([], []))
        executed = move(self.saved, self.actor, dest)
        self.assertTrue(executed["movementStopped"])
        self.assertEqual(executed["path"], option["path"][:1])
        self.assertEqual(self.actor["ap"], 0)

    def test_final_tile_overdraft_and_possible_stops_still_allow_arrival(self):
        self.actor.update(ap=2)
        board = self.saved["battlefield"]
        board["tiles"][1][1] = "hill"
        board["apCosts"]["hill"] = dict(baseCost=1, extraCost=2, extraChanceBasisPoints=10000)
        moves = public_battle(self.saved, "hero")["tactics"]["moves"]
        last = next(item for item in moves if item["position"] == dict(column=1, row=1))
        self.assertNotIn("maxReachableSteps", last)
        self.assertEqual(last["apAfter"], -1)
        board["apCosts"]["hill"].update(extraChanceBasisPoints=9999)
        moves = public_battle(self.saved, "hero")["tactics"]["moves"]
        possible = next(item for item in moves if item["position"] == dict(column=2, row=1))
        self.assertNotIn("maxReachableSteps", possible)
        self.assertTrue(possible["attackRange"])

    def test_tactics_separate_steps_base_ap_and_guaranteed_extra(self):
        board = self.saved["battlefield"]
        board["tiles"][1][1] = "hill"
        board["apCosts"]["hill"] = dict(baseCost=2, extraCost=1, extraChanceBasisPoints=10000)
        before = deepcopy(self.saved)
        moves = public_battle(self.saved, "hero")["tactics"]["moves"]
        dest = dict(column=2, row=1)
        move = next(item for item in moves if item["position"] == dest)
        self.assertEqual((move["cost"], move["apCost"]), (2, 3))
        self.assertEqual((move["minimumApCost"], move["maximumApCost"], move["apAfter"]), (4, 4, 1))
        self.assertEqual(self.saved, before)

        from app.postgres_game_movement import move as execute_move
        execute_move(self.saved, self.actor, dest)
        self.assertEqual(self.actor["ap"], move["apAfter"])

    def test_variable_ap_preview_includes_base_without_guaranteeing_remaining_ap(self):
        self.saved["battlefield"]["apCosts"]["grass"].update(extraCost=1, extraChanceBasisPoints=500)
        moves = public_battle(self.saved, "hero")["tactics"]["moves"]
        self.assertTrue(moves)
        for move in moves:
            self.assertEqual(move["apCost"], len(move["path"]))
            self.assertAlmostEqual(move["expectedApCost"], move["apCost"] * 1.05)
            self.assertEqual(move["maximumApCost"], move["apCost"] * 2)
            self.assertNotIn("apAfter", move)

    def test_old_log_and_new_attack(self):
        self.saved["spectatorActions"] = [dict(actorIndex=1, action="ATTACK", turnId=3,
                                                presentation=dict(targetIndex=0, sequence=0))]
        self.saved["actionCount"] = 1
        action = Action(battleId=self.saved["id"], turnId=4, type="ATTACK", targetId="enemy", endTurn=False)
        turn(self.saved, action, {"hp": 8})
        view = public_battle(self.saved, "hero")
        old, new = view["log"]
        self.assertNotIn("damage", old)
        self.assertEqual(old["targetId"], "hero")
        self.assertEqual((new["unitId"], new["targetId"], new["damage"]), ("hero", "enemy", 3))
        self.assertTrue(view["acted"])
        self.assertEqual(view["tactics"]["attackBlocker"], "INSUFFICIENT_AP")
        self.assertEqual(view["turnId"], 4)

    def test_final_hit_is_frozen_and_never_replayed_on_escape(self):
        record_action(self.saved, 1, "ATTACK", 0, damage=2)
        self.actor["hp"] = 0
        record_action(self.saved, 1, "ATTACK", 0, damage=8)
        record_action(self.saved, 1, "END_TURN")
        first, lethal, _ = action_log(self.saved)
        self.assertFalse(first["presentationHits"][0]["targetHealthDepleted"])
        self.assertEqual(first["targetHp"], 8)
        self.assertEqual(lethal["targetHp"], 0)
        self.assertNotEqual(first["executionId"], lethal["executionId"])
        self.assertEqual(lethal["presentationVersion"], 1)
        self.assertEqual(lethal["presentationHits"], [
            dict(id=lethal["executionId"] + ":0", targetId="hero", outcome="hit",
                 damage=8, targetHealthDepleted=True)
        ])
        for outcome in ("LOSE", "WIN", "SURRENDER"):
            result = {}
            attach_final_action(result, self.saved, outcome)
            self.assertEqual(result, {"finalAction": lethal} if outcome == "LOSE" else {})

    def test_legacy_result_requires_matching_participant_and_finished_battle(self):
        self.saved.update(status="FINISHED", result="WIN")
        last = dict(battleId=self.saved["id"], result="WIN")
        for change in (dict(participants=["other"]), dict(status="ACTIVE"), dict(result="LOSE"),
                       dict(id="another")):
            with self.subTest(change=change):
                result = last.copy()
                restore_result(result, dict(self.saved, **change), "hero")
                self.assertEqual(result, last)
        existing = dict(last, storySceneId="other")
        restore_result(existing, self.saved, "hero")
        self.assertEqual(existing["storySceneId"], "other")

    def test_legacy_hit_requires_confirmed_last_attack(self):
        self.saved.update(status="FINISHED", result="WIN")
        self.saved["units"][1]["hp"] = 0
        record_action(self.saved, 0, "ATTACK", 1, damage=4)
        hit = self.saved["spectatorActions"][0]
        hit.pop("targetHealthDepleted")
        last = dict(battleId=self.saved["id"], result="WIN")
        for change in (dict(damage=None), dict(presentation=None), dict(actorIndex=-1),
                       dict(targetHealthDepleted=False), dict(action="END_TURN"),
                       dict(presentation=dict(hit["presentation"], sequence=99)),
                       dict(presentation=dict(hit["presentation"], targetIndex=99))):
            with self.subTest(change=change):
                result = last.copy()
                restore_result(result, dict(self.saved, spectatorActions=[dict(hit, **change)]), "hero")
                self.assertEqual(result, dict(last, storySceneId="sample"))
        original = deepcopy(self.saved)
        existing = dict(last, finalAction={"executionId": "existing"})
        restore_result(existing, self.saved, "hero")
        self.assertEqual(existing["finalAction"], {"executionId": "existing"})
        self.assertEqual(self.saved, original)
        self.saved.pop("storySceneId")
        restore_result(last, self.saved, "hero")
        self.assertNotIn("storySceneId", last)
        self.assertEqual(last["finalAction"]["damage"], 4)
        self.assertNotIn("targetHp", last["finalAction"])

    def test_preparation_and_other_turn(self):
        self.saved.update(partyId="party", status="PREPARING", ready=[], votes=[], preparationDeadline=200)
        for status, viewer in (("PREPARING", "hero"), ("ACTIVE", "other")):
            self.saved["status"] = status
            view = public_battle(self.saved, viewer)
            self.assertFalse(view["tactics"]["canAct"])
            self.assertFalse(view["tactics"]["moves"])
            self.assertFalse(view["tactics"]["attacks"])

    def test_ordinary_legacy_battle(self):
        del self.saved["storySceneId"], self.saved["movementRandom"]
        del self.actor["ap"], self.actor["maxAp"]
        view = public_battle(self.saved, "hero")
        self.assertNotIn("storySceneId", view)
        self.assertNotIn("rulesVersion", view)
        self.assertEqual(len(view["tactics"]["moves"]), 2)


class BattleLootTests(TestCase):
    def test_report_restores_names_without_changing_settlement(self):
        from app.postgres_game_players import report_loot

        entry = dict(materialId="timber", quantity=1)
        shared = dict(entry, quantity=2, mineQuantity=1, recipients=[dict(id="participant-1", quantity=1)],
                      allocations=[dict(itemSequence=1, diceFace=2, recipientId="participant-1")])
        last = dict(materials=[entry], rewardDistribution=dict(materials=[shared]))
        original = deepcopy(last)
        expected = dict(name="마른 목질", nameTranslations=dict(ko="마른 목질", en="Dry Wood"))
        report = report_loot(last)
        self.assertEqual(report["materials"], [dict(entry, **expected)])
        self.assertEqual(report["rewardDistribution"]["materials"], [dict(shared, **expected)])
        self.assertEqual(last, original)

    def test_old_loot_and_missing_catalog_entries(self):
        from app.postgres_game_players import report_loot

        self.assertEqual(report_loot({}), dict(materials=[]))
        last = dict(materials=[None, {}, dict(materialId="retired", quantity=2, nameTranslations=dict(ko="옛 재료"))],
                    lostMaterials=[dict(materialId="unknown", quantity=1)])
        report = report_loot(last)
        self.assertEqual(report["materials"][0]["nameTranslations"], dict(ko="옛 재료", en="옛 재료"))
        self.assertEqual(report["lostMaterials"][0]["nameTranslations"], dict(ko="unknown", en="unknown"))
