from copy import deepcopy
from unittest import TestCase

from app.application.knowledge_migration import plan_migration
from app.domain.knowledge import KnowledgeCatalog
from app.postgres_game_observation import combat_points
from app.postgres_game_progression import skill_growth_counts
from app.postgres_game_tactics import available_battle_actions


class MigrationTests(TestCase):
    def setUp(self):
        self.rules = KnowledgeCatalog(dict(definitions=[
            dict(knowledgeId="physical_activity", entryRequirements={}, growthRequirements=dict(body="half")),
            dict(knowledgeId="longsword_technique", entryRequirements=dict(physical_activity=1),
                 growthRequirements=dict(body="half", physical_activity="half")),
            dict(knowledgeId="literacy", entryRequirements={}, growthRequirements=dict(intellect="third")),
            dict(knowledgeId="heat", entryRequirements={}, growthRequirements=dict(intellect="spellControl")),
        ]))
        self.mapping = {key: key for key in self.rules.rules if key != "heat"}
        self.mapping["fire_magic"] = "heat"
        self.record = dict(
            attributes=dict(body=4, intellect=3, spirit=4),
            skills=dict(physical_activity=3, longsword_technique=6, literacy=0, fire_magic=4),
            skillGrowthBaselines=dict(literacy=0, fire_magic=0),
            battleActionLoadout=[], battleSkillLoadout=["longsword_technique"], sp=9,
        )

    def plan(self, record):
        return plan_migration(record, self.rules, self.mapping, 1)

    def test_full_rights_and_round_trip(self):
        for explicit in (True, False):
            original = deepcopy(self.record)
            if not explicit:
                del original["battleActionLoadout"]
            plan = self.plan(original)
            self.assertFalse(plan.holds)
            changed = plan.apply(original)
            self.assertEqual(changed["knowledgeLevels"]["heat"], 4)
            self.assertEqual(changed["knowledgeGrowthBaselines"]["literacy"], 0)
            self.assertEqual(changed["knowledgeGrowthBaselines"]["physical_activity"], 1)
            self.assertEqual("battleActionLoadout" in changed, explicit)
            self.assertIn("longsword_return_wind", changed["learnedActions"])
            self.assertNotIn("physical_guard", changed["learnedActions"])
            self.assertEqual(available_battle_actions(changed), available_battle_actions(original))
            self.assertEqual(combat_points(changed), combat_points(original))
            self.assertEqual(skill_growth_counts(changed), skill_growth_counts(original))
            self.assertEqual(plan.apply(changed), changed)
            self.assertEqual(self.plan(changed).apply(changed), changed)
            self.assertEqual(plan.restore(changed), original)
            self.assertNotIn("learnedActions", original)

    def test_hold_without_partial_changes(self):
        for change in (
            dict(skills=dict(unregistered=1)),
            dict(skills=dict(physical_activity=1, longsword_technique=6)),
            dict(skills=dict(literacy=0), skillGrowthBaselines={}),
            dict(skills=dict(fire_magic=4), skillGrowthBaselines={}),
            dict(battleActionLoadout=["unknown"]),
            dict(learnedActions={}),
        ):
            record = self.record | change
            plan = self.plan(record)
            self.assertTrue(plan.holds)
            self.assertEqual(plan.candidate, record)
            with self.assertRaises(ValueError):
                plan.apply(record)

    def test_changes_require_reconciliation(self):
        plan = self.plan(self.record)
        changed = plan.apply(self.record)
        with self.assertRaises(ValueError):
            plan.apply(self.record | dict(sp=10))
        with self.assertRaises(ValueError):
            plan.restore(changed | dict(sp=10))
        plan.candidate["sp"] = 99
        with self.assertRaises(ValueError):
            plan.apply(self.record)

    def test_malformed_state_or_changed_mapping_stops_replay(self):
        migrated = self.plan(self.record).apply(self.record)
        self.assertTrue(self.plan(migrated | dict(learnedActions={"x": {}})).holds)
        self.assertTrue(self.plan(migrated | dict(knowledgeGrowthBaselines={})).holds)
        self.assertTrue(self.plan(self.record | dict(attributes=dict(body=True))).holds)
        self.assertTrue(self.plan(self.record | dict(battleActionLoadout=["longsword_cut"] * 2)).holds)
        del self.mapping["fire_magic"]
        self.assertTrue(self.plan(migrated).holds)

    def test_recheck_rejects_drift_in_levels_baselines_and_prerequisites(self):
        migrated = self.plan(self.record).candidate
        for field, key, value in (
            ("knowledgeLevels", "heat", 5), ("knowledgeGrowthBaselines", "heat", 1),
            ("attributes", "body", 1), ("skills", "literacy", False),
        ):
            record = deepcopy(migrated)
            record[field][key] = value
            self.assertTrue(self.plan(record).holds)
        del migrated["skills"]["fire_magic"]
        self.assertTrue(self.plan(migrated).holds)
