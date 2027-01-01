from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

from app.application.knowledge_rollout import review_player, stage_records
from app.domain.swordplay import TECHNIQUES, BODY_GUARD
from app.learning_policy import compile_policy, policy_for
from app.rule_errors import RuleError


class RolloutTests(TestCase):
    def setUp(self):
        mapping = dict(physical_activity="base", longsword_technique="blade")
        self.document = dict(mappingVersion=1, definitions=[
            dict(knowledgeId="base", entryRequirements={}, growthRequirements=dict(body="half")),
            dict(knowledgeId="blade", entryRequirements=dict(base=1), growthRequirements=dict(body="half")),
        ], legacyMapping=mapping, actionKnowledge=mapping, cardExercises={},
            actionLessons=[dict(actionId=action, minimumAttributes={}, routes=["lesson"])
                           for action in TECHNIQUES if action != BODY_GUARD])
        self.policy = compile_policy(self.document, TECHNIQUES)
        sample = dict(attributes=dict(body=5, intellect=3, spirit=4), skills=dict(physical_activity=3),
                      battleActionLoadout=["body_check"], sp=10)
        self.records = dict(first=sample, second=deepcopy(sample), active=sample | dict(battleId="battle"))
        self.reviews = {key: review_player(key, state, self.policy) for key, state in self.records.items()}
        self.approval = self.reviews["first"].approval_key()

    def test_round_trip_only_approved_records(self):
        approval = dict(first=self.approval)
        result = stage_records(self.records, self.reviews, approval, self.policy)
        saved = json.loads(json.dumps(result))
        self.assertEqual(stage_records(saved, self.reviews, approval, self.policy), result)
        self.assertEqual(saved["second"], self.records["second"])
        self.assertNotIn("knowledgeMigration", self.records["first"])
        self.assertEqual(stage_records(saved, self.reviews, approval, self.policy, restore=True), self.records)
        saved["first"]["skillCardReceipts"] = dict(event={})
        with self.assertRaises(ValueError):
            stage_records(saved, self.reviews, approval, self.policy, restore=True)

    def test_no_cross_player_approval_or_partial_batch(self):
        before = deepcopy(self.records)
        for approvals in (dict(second=self.approval),
                          dict(first=self.approval, active=self.reviews["active"].approval_key())):
            with self.assertRaises(ValueError):
                stage_records(self.records, self.reviews, approvals, self.policy)
            self.assertEqual(self.records, before)

    def test_same_version_changed_policy_blocks_write(self):
        record = self.reviews["first"].plan.candidate
        self.document["definitions"][0]["growthRequirements"]["body"] = "third"
        other = compile_policy(self.document, TECHNIQUES)
        with patch("app.learning_policy.published_policy", return_value=other):
            with self.assertRaises(RuleError):
                policy_for(record)
        with self.assertRaises(ValueError):
            stage_records(self.records, self.reviews, dict(first=self.approval), other)
        self.assertTrue(review_player("first", record, other).holds)

    def test_policy_unavailable_keeps_existing_actions_visible_and_disables_growth(self):
        from app.application.player_view import add_learning_view

        record = self.reviews["first"].plan.candidate
        before = deepcopy(record)
        with patch("app.learning_policy.published_policy", return_value=None):
            me = dict(skills=record["skills"])
            add_learning_view(me, record, "first")
            self.assertTrue(me["knowledgeReadOnly"])
            self.assertIn("body_check", me["learnedActionIds"])
            self.assertIn("body_check", me["availableBattleActionIds"])
            self.assertNotIn("skillGrowthShortfalls", me)
            self.assertNotIn("practiceChoices", me)
            with self.assertRaises(RuleError):
                policy_for(record)
        self.assertEqual(record, before)
