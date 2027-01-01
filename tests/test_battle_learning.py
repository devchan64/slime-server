"""복기는 전투 입력 대신 확정 피해와 실제 경로에서만 후보를 수집한다."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app.battle_commands import Action
from app.domain import battle_learning as review, swordplay
from app.domain.action_learning import ActionLessons
from app.domain.knowledge import KnowledgeCatalog
from app.learning_policy import battle_choices, learn_from_battle
from app.postgres_game_combat import record_action, strike, turn
from app.postgres_game_tactics import capture_tactics, deal_skill_hit
from app.rule_errors import RuleError


def cell(x):
    return dict(column=x, row=1)


def fighter(key, side, x):
    return dict(id=key, side=side, position=cell(x), hp=100, maxHp=100, attack=20, defense=0,
                range=[1, 1], equipment=dict(slots={}))


class BattleLearningTests(TestCase):
    def setUp(self):
        self.hero = fighter("hero", "ally", 1)
        self.foe = fighter("foe", "enemy", 2)
        self.hero["equipment"]["slots"]["main_hand"] = dict(category="longsword", currentDurability=20)
        self.battle = dict(id=str(uuid4()), turnId=1, status="ACTIVE", participants=["hero"],
                           units=[self.hero, self.foe], battlefield=dict(columns=6, rows=3, blocked=[],
                           elevations=[[0]*6 for _ in range(3)]))
        capture_tactics(self.hero, dict(attributes=dict(body=5, spirit=5), skills=dict(physical_activity=2,
                        longsword_technique=6), battleActionLoadout=[]))
        self.state = dict(eligible=sorted(review.SUPPORTED), earned=[], first=True, waiting={}, current={})
        self.battle[review.REVIEWS] = {"hero": self.state}

    def test_real_turn_guard_and_basic_attack(self):
        self.hero["equipment"]["slots"].clear()
        self.hero.pop("basicAttackAvailable")
        original = deepcopy(self.battle)
        original.pop(review.REVIEWS)
        guard = Action(type="SKILL", actionId="physical_guard", turnId=1, battleId=self.battle["id"])
        attack = Action(type="ATTACK", targetId="foe", turnId=2, battleId=self.battle["id"])
        for command in (guard, attack):
            for battle in (original, self.battle):
                turn(battle, command, dict(hp=battle["units"][0]["hp"]))
        self.assertEqual(set(self.state["earned"]), {
            "crouch", "body_check", "hunting_strike"})
        self.assertEqual({k:v for k,v in self.battle.items() if k != review.REVIEWS}, original)

    def test_party_hit_and_first_action(self):
        friend = fighter("friend", "ally", 0)
        self.battle["units"].append(friend)
        strike(self.battle, self.foe, friend)
        self.battle["turnId"] += 3
        review.start_action(self.battle, self.hero)
        strike(self.battle, self.hero, self.foe)
        self.assertEqual(set(self.state["earned"]), {"escort_protect", "hunting_ambush"})

    def test_one_turn_guard_window(self):
        self.hero["battleSkillActions"][swordplay.SWORD_GUARD] = swordplay.TECHNIQUES[swordplay.SWORD_GUARD]
        swordplay.activate_guard(self.hero, swordplay.SWORD_GUARD)
        strike(self.battle, self.foe, self.hero, True)
        review.start_action(self.battle, self.hero)
        deal_skill_hit(self.battle, self.hero, swordplay.TECHNIQUES[swordplay.CUT], self.foe, swordplay.CUT, {})
        self.assertIn("longsword_return_wind", self.state["earned"])
        self.state["earned"].clear()
        self.battle["turnId"] += 1
        review.start_action(self.battle, self.hero)
        deal_skill_hit(self.battle, self.hero, swordplay.TECHNIQUES[swordplay.CUT], self.foe, swordplay.CUT, {})
        self.assertEqual(self.state["earned"], [])

    def test_guard_rally_requires_reduction(self):
        friend = fighter("friend", "ally", 0)
        self.battle["units"].append(friend)
        review.start_action(self.battle, self.hero)
        record_action(self.battle, 0, "SKILL", action_id="physical_guard")
        strike(self.battle, self.foe, friend)
        self.assertFalse(self.state["earned"])
        friend["battleSkillActions"] = self.hero["battleSkillActions"]
        swordplay.activate_guard(friend, swordplay.BODY_GUARD)
        strike(self.battle, self.foe, friend, True)
        self.assertEqual(self.state["earned"], ["escort_rally_guard"])

    def test_movement_uses_actual_traversal(self):
        strike(self.battle, self.foe, self.hero)
        review.start_action(self.battle, self.hero)
        for x in (0, 1):
            origin = self.hero["position"]
            self.hero["position"] = cell(x)
            record_action(self.battle, 0, "MOVE", movement=dict(origin=origin, path=[cell(x)]))
        strike(self.battle, self.hero, self.foe)
        self.assertEqual(set(self.state["earned"]), {"retreat", "short_charge", "hunting_strike"})

    def test_no_credit_for_miss_or_disarmed_actor(self):
        self.hero["equipment"]["slots"].clear()
        review.start_action(self.battle, self.hero)
        with patch("app.postgres_game_combat.physical_damage", return_value=0):
            strike(self.battle, self.foe, self.hero)
        strike(self.battle, self.hero, self.foe)
        self.assertFalse(self.state["earned"])
        self.assertFalse(self.state["waiting"])

    def test_settlement_selection_is_personal_and_exclusive(self):
        rules = KnowledgeCatalog(dict(definitions=[
            dict(knowledgeId="blade", entryRequirements={}, growthRequirements=dict(body="half")),
        ]))
        choices = [swordplay.CUT, swordplay.SWORD_GUARD]
        actions = {k: swordplay.TECHNIQUES[k] for k in choices}
        lessons = ActionLessons(rules, actions, dict(longsword_technique="blade"),
                                [dict(actionId=k, routes=["battle"], minimumAttributes={}) for k in choices], 1)
        data = dict(knowledgeLevels=dict(blade=2), learnedActions={}, attributes=dict(body=1))
        review.begin(self.battle, "hero", data, lessons)
        review.start_action(self.battle, self.hero)
        swordplay.activate_guard(self.hero, swordplay.BODY_GUARD)
        strike(self.battle, self.foe, self.hero, True)
        review.settle(self.battle, "hero", data, lessons)
        event = self.battle["id"]
        with patch("app.learning_policy.policy_for", return_value=SimpleNamespace(lessons=lessons, version=1)):
            self.assertEqual(battle_choices(data, "other"), [])
            self.assertEqual(battle_choices(data, "hero"), [dict(battleId=event, actionIds=choices)])
            with self.assertRaises(RuleError):
                learn_from_battle(data, "other", event, choices[0])
            learn_from_battle(data, "hero", event, choices[0])
            completed = deepcopy(data)
            review.settle(self.battle, "hero", data, lessons)
            self.assertEqual(data, completed)
            self.assertEqual(battle_choices(data, "hero"), [])
            with self.assertRaises(RuleError):
                learn_from_battle(data, "hero", event, choices[1])
        self.assertEqual(list(data["learnedActions"]), choices[:1])

    def test_longsword_reviews_are_reachable_without_basic_attack(self):
        self.assertFalse(self.hero["basicAttackAvailable"])
        guard = Action(type="SKILL", actionId="physical_guard", turnId=1, battleId=self.battle["id"])
        turn(self.battle, guard, dict(hp=100))
        self.assertIn("longsword_cut", self.state["earned"])
        self.assertIn("longsword_guard", self.state["earned"])
        for key in (swordplay.CUT, swordplay.SWORD_GUARD):
            self.hero["battleSkillActions"][key] = swordplay.TECHNIQUES[key]
        block = Action(type="SKILL", actionId="longsword_guard", turnId=2, battleId=self.battle["id"])
        turn(self.battle, block, dict(hp=self.hero["hp"]))
        cut = Action(type="SKILL", actionId="longsword_cut", targetId="foe", turnId=3, battleId=self.battle["id"])
        turn(self.battle, cut, dict(hp=self.hero["hp"]))
        self.assertIn("longsword_return_wind", self.state["earned"])

    def test_ambush_waits_through_empty_turn_but_guard_consumes_first_action(self):
        friend = fighter("friend", "ally", 0)
        capture_tactics(friend, dict(attributes=dict(body=5, spirit=5), skills=dict(physical_activity=1),
                                     battleActionLoadout=[]))
        self.hero["equipment"]["slots"].clear()
        self.hero.pop("basicAttackAvailable")
        self.foe["range"] = [2, 2]
        self.battle.update(participants=["hero", "friend"], actorIndex=0,
                           units=[self.hero, friend, self.foe])
        for wait in (True, False):
            battle = deepcopy(self.battle)
            commands = [
                dict(type="END_TURN") if wait else dict(type="SKILL", actionId="physical_guard"),
                dict(type="SKILL", actionId="physical_guard"),
                dict(type="ATTACK", targetId="foe"),
            ]
            for command in commands:
                turn(battle, Action(**command, battleId=battle["id"], turnId=battle["turnId"]), dict(hp=100))
            earned = battle[review.REVIEWS]["hero"]["earned"]
            self.assertIn("escort_protect", earned)
            self.assertEqual("hunting_ambush" in earned, wait)
            self.assertEqual("escort_rally_guard" in earned, not wait)

    def test_review_settlement_requires_current_participant_and_normal_result(self):
        from unittest.mock import Mock
        from app.application.battle_turn import grant_result

        for outcome, status, player, battle_id, accepted in (
            ("WIN", "ACTIVE", "hero", self.battle["id"], True),
            ("LOSE", "ACTIVE", "hero", self.battle["id"], True),
            ("SURRENDER", "ACTIVE", "hero", self.battle["id"], False),
            ("PREPARATION_FAILED", "ACTIVE", "hero", self.battle["id"], False),
            ("WIN", "FINISHED", "hero", self.battle["id"], False),
            ("WIN", "ACTIVE", "spectator", self.battle["id"], False),
            ("WIN", "ACTIVE", "hero", "other", False),
        ):
            with self.subTest(outcome=outcome, status=status, player=player, battle_id=battle_id), patch(
                "app.learning_policy.readable_policy", return_value=SimpleNamespace(lessons=Mock())
            ), patch.object(review, "settle") as settle, patch(
                "app.application.battle_turn.safe_start_position", return_value=cell(0)
            ), patch("app.postgres_game_achievements.settle_battle"):
                data = dict(hp=1, coins=0, battleId=battle_id)
                grant_result(Mock(), dict(id=player, data=data), {}, {}, dict(self.battle, status=status),
                             outcome, dict(coins=0, materials=[]), 1)
                self.assertEqual(settle.call_count, int(accepted))
