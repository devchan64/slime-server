"""시작 경로별 승인, 기준선 격리, 시즌 전환 보류를 공개 표본으로 확인한다."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from app.application import season_start, world_entry
from app.domain import game_states, story_regions, world_season
from app.domain.swordplay import BODY_GUARD, TECHNIQUES
from app.learning_policy import SEASON_RESTART, compile_policy, initialize_learning, policy_for
from app.postgres_game_progression import growth_quotes
from app.postgres_game_tactics import available_battle_actions
from app.rule_errors import RuleError


class LearningStartTests(TestCase):
    def setUp(self):
        mapping = dict(physical_activity="body_control", longsword_technique="blade",
                       speaking="speech", literacy="reading")
        self.document = dict(mappingVersion=1, definitions=[
            dict(knowledgeId="body_control", entryRequirements={}, growthRequirements=dict(body="half")),
            dict(knowledgeId="blade", entryRequirements=dict(body_control=1), growthRequirements=dict(body="half")),
            dict(knowledgeId="speech", entryRequirements={}, growthRequirements=dict(intellect="half")),
            dict(knowledgeId="reading", entryRequirements={}, growthRequirements=dict(intellect="half")),
        ], legacyMapping=mapping, actionKnowledge={key: mapping[key] for key in ("physical_activity", "longsword_technique")},
            cardExercises={}, actionLessons=[dict(actionId=key, minimumAttributes={}, routes=["lesson"])
                                           for key in TECHNIQUES if key != BODY_GUARD])
        self.active = self.enterContext(patch("app.learning_policy.published_policy", return_value=None))
        self.enterContext(patch.object(world_entry, "safe_start_position", return_value=dict(column=1, row=2)))
        self.fields = dict(iseulon={})
        self.world = world_entry.world_profile(self.fields)
        self.profile = deepcopy(world_entry.initial())

    def approve(self, scopes):
        self.active.return_value = compile_policy(self.document | dict(startingKnowledge=scopes), TECHNIQUES)

    def start(self, profile, scope):
        return world_entry.starting_data("sample", "hero", profile, 0, story_pending=False, learning_scope=scope)

    def test_only_approved_starts_grant_knowledge_without_legacy_actions(self):
        legacy = self.start(self.profile, story_regions.GARAM)
        self.approve({story_regions.GARAM: self.profile["skills"]})
        data = self.start(self.profile, story_regions.GARAM)
        self.assertEqual(growth_quotes(data), growth_quotes(legacy))
        self.assertEqual(data["knowledgeLevels"], dict(body_control=1, reading=1))
        self.assertEqual(data["learnedActions"], {})
        self.assertEqual(data["battleActionLoadout"], [])
        self.assertEqual(set(available_battle_actions(data)), {BODY_GUARD})
        self.assertNotIn("knowledgeLevels", self.start(self.world, game_states.WORLD_STORY))
        data["attributes"]["body"] += 1
        data["knowledgeLevels"]["reading"] += 1
        self.assertEqual(data["attributeGrowthBaselines"]["body"], 1)
        self.assertEqual(self.profile["attributes"]["body"], 1)
        self.assertEqual(data["knowledgeGrowthBaselines"]["reading"], 1)
        with self.assertRaises(RuleError):
            initialize_learning(data, story_regions.GARAM)

    def test_stale_profile_or_missing_prerequisite_has_no_partial_grant(self):
        data = self.start(self.profile, story_regions.GARAM)
        before = deepcopy(data)
        self.approve({story_regions.GARAM: dict(physical_activity=1)})
        with self.assertRaises(RuleError):
            initialize_learning(data, story_regions.GARAM)
        self.assertEqual(data, before)
        bad = dict(longsword_technique=1)
        self.approve({story_regions.GARAM: bad})
        with self.assertRaises(RuleError):
            self.start(self.profile | dict(skills=bad), story_regions.GARAM)
        for starts in (dict(unknown=bad), dict(garam=dict(unknown=1)), dict(garam=dict(literacy=True))):
            with self.assertRaises(ValueError):
                self.approve(starts)

    def test_season_restart_preserves_old_record_and_requires_separate_approval(self):
        starters = {game_states.WORLD_STORY: self.world["skills"]}
        self.approve(starters)
        old = self.start(self.world, game_states.WORLD_STORY)
        self.assertEqual(old["knowledgeLevels"]["speech"], 0)
        start = 3 * 86400 + 15 * 3600
        old.update(worldSeasonId="old", worldSeasonStartsAt=start, worldSeasonPolicyVersion=1,
                   actionOpportunities=dict(previous={}), skillCards=dict(sample={}))
        before = deepcopy(old)
        now = start + world_season.DURATION
        series = dict(worldSeasonId="new", worldSeasonStartsAt=now, worldSeasonPolicyVersion=1)
        args = ("sample", old, series, self.fields, now, None)
        with self.assertRaises(ValueError):
            season_start.next_character(*args)
        self.active.return_value = None
        with self.assertRaises(RuleError):
            season_start.next_character(*args)
        self.approve(starters | {SEASON_RESTART: self.world["skills"]})
        fresh = season_start.next_character(*args)
        self.assertIsNotNone(policy_for(fresh))
        self.assertEqual(fresh["knowledgeLevels"], dict(body_control=1, speech=0))
        self.assertEqual(fresh["learnedActions"], {})
        self.assertNotIn("actionOpportunities", fresh)
        self.assertNotIn("skillCards", fresh)
        self.assertEqual(old, before)
