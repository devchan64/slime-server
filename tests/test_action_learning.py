"""공개 길바람 표본으로 전수 사건과 기존 성장 거래의 경계를 검사한다."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.domain import swordplay
from app.domain.action_learning import ActionLessons
from app.domain.knowledge import KnowledgeCatalog
from app.domain.skill_loadout import ActionSource
from app.learning_policy import LearningPolicy, fingerprint
from app.postgres_game_economy import card_command
from app.postgres_game_progression import grow_skill, study_choices, study_knowledge
from app.postgres_game_tactics import available_battle_actions
from app.rule_errors import RuleError
from app.story_first_hunt import teach


class ActionLearningTests(TestCase):
    def setUp(self):
        self.mapping = dict(physical_activity="physical_activity", longsword_technique="longsword_technique")
        self.rules = KnowledgeCatalog(dict(definitions=[
            dict(knowledgeId="sample", entryRequirements=dict(physical_activity=2),
                 growthRequirements=dict(body="half")),
            dict(knowledgeId="physical_activity", entryRequirements={}, growthRequirements=dict(body="half")),
            dict(knowledgeId="longsword_technique", entryRequirements=dict(physical_activity=1),
                 growthRequirements=dict(body="half", physical_activity="half")),
        ]))
        self.routes = [
            dict(actionId="longsword_cut", minimumAttributes={}, routes=["lesson", "card", "battle"]),
            dict(actionId="longsword_guard", minimumAttributes={}, routes=["lesson", "battle"]),
            dict(actionId="longsword_wind_path", minimumAttributes={}, routes=["transmission"]),
            dict(actionId="longsword_return_wind", minimumAttributes=dict(spirit=3), routes=["lesson"]),
        ]
        self.lessons = ActionLessons(self.rules, swordplay.TECHNIQUES, self.mapping, self.routes, 1)
        policy = LearningPolicy(1, self.mapping, self.lessons, {"sample": {2: "longsword_cut"}})
        self.activation = patch("app.learning_policy.published_policy", return_value=policy)
        self.activation.start()
        self.addCleanup(self.activation.stop)
        self.data = dict(
            name="sample", mode="FIELD", cp=0, cpGeneral=0, cpSeasonal=0, sp=30,
            knowledgeMigration=dict(version=1, mappingVersion=1, mappingHash=fingerprint(self.mapping)),
            attributes=dict(body=3, spirit=2, intellect=1),
            knowledgeLevels=dict(physical_activity=3), knowledgeGrowthBaselines=dict(physical_activity=1),
            skills=dict(physical_activity=3), skillGrowthBaselines=dict(physical_activity=1),
            learnedActions={}, battleActionLoadout=[],
        )

    def use_card(self, edition=2):
        spec = dict(grantsSkill="longsword_technique", literacyRequired=0, version=edition)
        self.data["skillCards"] = dict(sample=dict(definitionSnapshot=spec))
        card_command(None, dict(data=self.data, id="one"), SimpleNamespace(requestId="use"), "sample", None, 1)

    def test_card_needs_correct_edition_and_successful_practice(self):
        self.use_card()
        self.assertEqual(self.data["skillCards"], {})
        self.assertEqual(self.data["knowledgeLevels"]["longsword_technique"], 0)
        before = deepcopy(self.data)
        with self.assertRaises(RuleError):
            self.lessons.complete(self.data, "one", "use", swordplay.CUT, ActionSource.CARD)
        self.assertEqual(before, self.data)
        grow_skill(self.data, "longsword_technique")
        self.assertEqual(self.data["sp"], 29)
        self.assertEqual(self.data["knowledgeLevels"]["longsword_technique"], 1)
        self.assertNotIn(swordplay.CUT, available_battle_actions(self.data))
        with self.assertRaises(RuleError):
            self.lessons.complete(self.data, "other", "use", swordplay.CUT, ActionSource.CARD)
        self.assertTrue(self.lessons.complete(self.data, "one", "use", swordplay.CUT, ActionSource.CARD))
        self.assertFalse(self.lessons.complete(self.data, "one", "use", swordplay.CUT, ActionSource.CARD))
        self.assertIn(swordplay.CUT, available_battle_actions(self.data))
        self.assertEqual(self.data["battleActionLoadout"], [])

    def test_unlisted_edition_and_missing_prerequisite(self):
        self.data["knowledgeLevels"].clear()
        with self.assertRaises(RuleError):
            self.use_card()
        self.assertIn("sample", self.data["skillCards"])
        self.assertNotIn("longsword_technique", self.data["skills"])
        self.data["knowledgeLevels"]["physical_activity"] = 3
        self.use_card(1)
        self.assertFalse(self.data["actionOpportunities"])

    def test_joint_lesson_is_atomic(self):
        self.data["attributes"]["body"] = 0
        before = deepcopy(self.data)
        with self.assertRaises(RuleError):
            teach(self.data, "longsword_technique", "one")
        self.assertEqual(before, self.data)
        self.data["attributes"]["body"] = 3
        self.assertTrue(teach(self.data, "longsword_technique", "one"))
        self.assertEqual(set(self.data["learnedActions"]), {swordplay.CUT})
        self.assertFalse(teach(self.data, "longsword_technique", "one"))

    def test_one_settled_encounter_cannot_grant_two_actions(self):
        self.data["knowledgeLevels"]["longsword_technique"] = 2
        source = ActionSource.BATTLE
        choices = [swordplay.CUT, swordplay.SWORD_GUARD]
        self.lessons.offer(self.data, "one", source, "fight", choices)
        self.lessons.complete(self.data, "one", "fight", swordplay.CUT, source)
        self.lessons.offer(self.data, "one", source, "fight", choices)
        with self.assertRaises(RuleError):
            self.lessons.complete(self.data, "one", "fight", swordplay.SWORD_GUARD, source)
        self.assertEqual(set(self.data["learnedActions"]), {swordplay.CUT})

    def test_other_route_does_not_consume_choice_and_spirit_is_checked(self):
        self.data["knowledgeLevels"]["longsword_technique"] = 6
        self.lessons.offer(self.data, "one", ActionSource.BATTLE, "fight", [swordplay.CUT, swordplay.SWORD_GUARD])
        for key in (swordplay.CUT, swordplay.RETURN_WIND):
            self.lessons.offer(self.data, "one", ActionSource.LESSON, key, [key])
        self.lessons.complete(self.data, "one", swordplay.CUT, swordplay.CUT, ActionSource.LESSON)
        with self.assertRaises(RuleError):
            self.lessons.complete(self.data, "one", "fight", swordplay.CUT, ActionSource.BATTLE)
        self.lessons.complete(self.data, "one", "fight", swordplay.SWORD_GUARD, ActionSource.BATTLE)
        with self.assertRaises(RuleError):
            self.lessons.complete(self.data, "one", swordplay.RETURN_WIND, swordplay.RETURN_WIND, ActionSource.LESSON)
        self.assertEqual(len(self.data["learnedActions"]), 2)

    def test_invalid_catalog_and_wrong_route(self):
        for routes in (self.routes[:-1], self.routes + self.routes[:1],
                       self.routes[:-1] + [self.routes[-1] | dict(routes=["legacy"])]):
            with self.assertRaises(ValueError):
                ActionLessons(self.rules, swordplay.TECHNIQUES, self.mapping, routes, 1)
        with self.assertRaises(ValueError):
            self.lessons.offer(self.data, "one", ActionSource.INNATE, "seed", [swordplay.CUT])

    def test_profile_sources_do_not_bypass_requirements(self):
        levels = dict(physical_activity=2, longsword_technique=3)
        sources = {swordplay.WIND_PATH: ActionSource.TRANSMISSION}
        state = self.lessons.starting_rights("sample", levels, {"body": 2}, False, sources)
        self.assertEqual(set(state), {swordplay.WIND_PATH})
        with self.assertRaises(ValueError):
            self.lessons.starting_rights("sample", levels, {"body": 1}, False, sources)
        with self.assertRaises(ValueError):
            self.lessons.starting_rights("sample", levels, {"body": 2}, False,
                                         {swordplay.WIND_PATH: ActionSource.INNATE})

    def test_publication_separates_approval_from_action_mapping(self):
        from app.learning_policy import compile_policy
        doc = dict(definitions=[
            dict(knowledgeId="base", entryRequirements={}, growthRequirements=dict(body="half")),
            dict(knowledgeId="blade", entryRequirements=dict(base=1), growthRequirements=dict(body="half")),
        ], mappingVersion=1, legacyMapping=dict(physical_activity="base"),
           actionKnowledge=dict(physical_activity="base", longsword_technique="blade"),
           actionLessons=self.routes, cardExercises={})
        policy = compile_policy(doc, swordplay.TECHNIQUES)
        self.assertEqual(policy.lessons.rules[swordplay.CUT].knowledge, "blade")
        with self.assertRaises(RuleError):
            policy.knowledge_id("longsword_technique")
        doc["legacyMapping"]["longsword_technique"] = "base"
        with self.assertRaises(ValueError):
            compile_policy(doc, swordplay.TECHNIQUES)


    def test_study_charges_once_and_never_grants_actions(self):
        names = dict(ko="표본", en="Sample")
        subject = dict(names=names, facilityId="shop", facilityNames=names)
        with self.assertRaises(ValueError):
            LearningPolicy(1, self.mapping, self.lessons, {}, {"physical_activity": subject})
        policy = LearningPolicy(1, self.mapping, self.lessons, {}, {"sample": subject})
        with patch("app.learning_policy.published_policy", return_value=policy):
            data = self.data
            def reject(target, place):
                before = deepcopy(data)
                with self.assertRaises(RuleError):
                    study_knowledge(data, "sample", target, place)
                self.assertEqual(data, before)

            reject(0, None)
            reject(0, "other")
            data["knowledgeLevels"]["physical_activity"] = 1
            reject(0, "shop")
            data["knowledgeLevels"]["physical_activity"] = 3
            study_knowledge(data, "sample", 0, "shop")
            self.assertEqual(data["sp"], 30)
            reject(0, "shop")
            reject(2, None)
            data["sp"] = 0
            reject(1, None)
            data["sp"] = 30
            cost = int(study_choices(data)[0]["cost"])
            study_knowledge(data, "sample", 1, None)
            reject(1, None)
            self.assertEqual(data["sp"], 30 - cost)
            self.assertNotIn("sample", data["skills"])
            self.assertEqual(data["learnedActions"], {})

    def test_practice_checks_recipient_edition_sequence_and_duplicate_sources(self):
        from app.domain.action_practice import choices, practice

        names = dict(ko="베기", en="Cut")
        drill = dict(names=names, steps=[dict(ko="들기", en="Raise"), dict(ko="베기", en="Cut")])
        routes = dict(card=drill, lesson=dict(drill, facilityId="teacher", facilityNames=names))
        policy = LearningPolicy(1, self.mapping, self.lessons, {"sample": {2: swordplay.CUT}},
                                drills={swordplay.CUT: routes})
        self.use_card()
        data = self.data
        self.assertEqual(choices(data, policy, "one"), [])
        grow_skill(data, "longsword_technique")
        self.assertEqual(len(choices(data, policy, "one")), 2)
        self.assertEqual(len(choices(data, policy, "other")), 1)

        def attempt(player="one", source=ActionSource.CARD, place=None, event=None, moves=None):
            return practice(data, policy, player, "demo", swordplay.CUT, source, place, event, moves or [])

        with self.assertRaises(RuleError):
            attempt(source=ActionSource.LESSON)
        with self.assertRaises(RuleError):
            attempt(event="use", moves=["first", "second"])
        del data["actionOpportunities"]["use"]
        receipt = data["skillCardReceipts"].pop("use")
        with self.assertRaises(RuleError):
            attempt()
        data["skillCardReceipts"]["use"] = receipt
        attempt()
        attempt(source=ActionSource.LESSON, place="teacher")
        card, lesson = choices(data, policy, "one")
        moves = [step["moveId"] for step in card["steps"]]
        before = deepcopy(data)
        for args in (dict(player="other", moves=moves), dict(moves=moves[::-1]),
                     dict(moves=moves[:1]), dict(moves=moves[:1] * 2)):
            with self.assertRaises(RuleError):
                attempt(event="use", **args)
            self.assertEqual(data, before)
        data["actionOpportunities"]["use"]["cardEdition"] = 1
        with self.assertRaises(RuleError):
            attempt(event="use", moves=moves)
        data["actionOpportunities"]["use"]["cardEdition"] = 2
        self.assertTrue(attempt(event="use", moves=moves)["completed"])
        with self.assertRaises(RuleError):
            attempt(source=ActionSource.LESSON, place="teacher", event=lesson["eventId"],
                    moves=[step["moveId"] for step in lesson["steps"]])
        self.assertEqual(choices(data, policy, "one"), [])
        self.assertEqual(data["sp"], 29)
        self.assertEqual(data["skillCards"], {})
        self.assertEqual(data["battleActionLoadout"], [])
        self.assertEqual(data["learnedActions"][swordplay.CUT]["sourceKind"], "card")

    def test_long_sword_status_follows_main_hand_and_durability(self):
        from app.application.player_view import add_learning_view

        me = dict(skills=self.data["skills"])
        for weapon, expected in [(None, False), (dict(category="longsword", currentDurability=30), True),
                                 (dict(category="longsword", currentDurability=0), False),
                                 (dict(category="staff", currentDurability=20), False)]:
            self.data["equipmentLoadout"] = dict(slots=dict(main_hand=weapon))
            add_learning_view(me, self.data, "one")
            self.assertIs(me["longswordEquipped"], expected)

    def test_learning_view_reports_permanent_shortfalls_until_learned(self):
        from app.application.player_view import add_learning_view

        self.use_card()
        me = dict(skills=self.data["skills"])
        add_learning_view(me, self.data, "one")
        missing = me["actionLearningShortfalls"]["longsword_return_wind"]
        self.assertEqual(missing["spirit"], dict(current=2, required=3))
        self.assertEqual(missing["longsword_technique"]["current"], 0)
        grow_skill(self.data, "longsword_technique")
        add_learning_view(me, self.data, "one")
        self.assertEqual(me["actionLearningShortfalls"]["longsword_cut"], {})
        self.lessons.complete(self.data, "one", "use", swordplay.CUT, ActionSource.CARD)
        add_learning_view(me, self.data, "one")
        self.assertNotIn("longsword_cut", me["actionLearningShortfalls"])
        self.assertIn("longsword_cut", me["learnedActionIds"])
        self.assertEqual(me["battleActionLoadout"], [])

    def test_first_lesson_after_card_keeps_paid_growth_and_grants_only_cut(self):
        from app.story_first_hunt import SCENE
        from app.postgres_game_progression import skill_growth_counts

        self.use_card()
        original = deepcopy(self.data)
        for paid in (0, 1, 2):
            data = deepcopy(original)
            for _ in range(paid):
                grow_skill(data, "longsword_technique")
            balance = data["sp"]
            self.assertTrue(teach(data, "longsword_technique", "one"))
            self.assertEqual(data["actionOpportunities"][SCENE]["recipientId"], "one")
            self.assertEqual(set(data["learnedActions"]), {swordplay.CUT})
            self.assertEqual(data["knowledgeLevels"]["longsword_technique"], max(paid, 1))
            self.assertEqual(skill_growth_counts(data)["longsword_technique"], paid)
            self.assertEqual(data["sp"], balance)
            after = deepcopy(data)
            self.assertFalse(teach(data, "longsword_technique", "one"))
            self.assertEqual(data, after)
