from copy import deepcopy
from unittest import TestCase

from app.domain.action_learning import ActionLessons
from app.domain.knowledge import KnowledgeCatalog
from app.domain.swordplay import TECHNIQUES
from app.learning_policy import LearningPolicy
from app.monster_knowledge import apply_profiles, profile_hash


class ProfileTransitionTests(TestCase):
    def setUp(self):
        knowledge = KnowledgeCatalog(dict(definitions=[
            dict(knowledgeId="base", entryRequirements={}, growthRequirements=dict(body="half")),
            dict(knowledgeId="blade", entryRequirements=dict(base=1), growthRequirements=dict(body="half")),
        ]))
        mapping = dict(longsword_technique="blade", physical_activity="base")
        routes = [dict(actionId=key, minimumAttributes={}, routes=["transmission"]) for key in TECHNIQUES
                  if key != "physical_guard"]
        lessons = ActionLessons(knowledge, TECHNIQUES, mapping, routes, 1)
        self.policy = LearningPolicy(1, mapping, lessons, {})
        self.species = dict(body=5, spirit=4)
        self.entry = dict(skills=dict(longsword_technique=4), feedingAnatomy=False,
                          battleActionLoadout=["longsword_cut"])
        self.spec = dict(profileHash=profile_hash(self.entry, self.species),
                         knowledgeLevels=dict(base=1, blade=4), actionSources=dict(longsword_cut="transmission"))

    def convert(self, overlays):
        base, _ = apply_profiles(dict(sample=self.entry), {}, dict(sample=self.species),
                                 overlays, self.policy, TECHNIQUES)
        return base["sample"]

    def test_keep_unassigned_rights_and_baseline(self):
        before = deepcopy(self.entry)
        result = self.convert(dict(sample=self.spec))
        self.assertEqual(result["learnedActions"]["longsword_cut"]["sourceKind"], "transmission")
        self.assertEqual(result["learnedActions"]["longsword_guard"]["sourceKind"], "legacy")
        self.assertEqual(result["battleActionLoadout"], ["longsword_cut"])
        result["skills"]["longsword_technique"] += 1
        self.assertEqual(result["observationBaseline"], before)
        self.assertEqual(self.entry, before)

    def test_stale_or_invalid_approval_never_changes_original(self):
        before = deepcopy(self.entry)
        for changes in (dict(profileHash="stale"), dict(actionSources={}),
                        dict(actionSources=dict(longsword_cut="card")),
                        dict(knowledgeLevels=dict(base=0, blade=4)),
                        dict(knowledgeLevels=dict(base=1, blade=5))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.convert(dict(sample=self.spec | changes))
        with self.assertRaises(ValueError):
            self.convert(dict(sample=self.spec, pending=self.spec))
        self.assertEqual(self.entry, before)
