from copy import deepcopy
from unittest import TestCase

from app.domain.knowledge import KnowledgeCatalog
from app.game_ledger import DOCUMENT_VALIDATORS


class KnowledgeTests(TestCase):
    def setUp(self):
        self.source = dict(definitions=[
            dict(knowledgeId="base", entryRequirements={}, growthRequirements=dict(intellect="half")),
            dict(knowledgeId="left", entryRequirements=dict(base=1), growthRequirements=dict(base="third")),
            dict(knowledgeId="right", entryRequirements=dict(base=2), growthRequirements=dict(base="advanced")),
            dict(knowledgeId="joint", entryRequirements=dict(left=1, right=1),
                 growthRequirements=dict(body="afterThree")),
        ])
        self.catalog = KnowledgeCatalog(self.source)

    def test_shared_path_and_frozen_input(self):
        self.source["definitions"][0]["growthRequirements"].clear()
        path = self.catalog.path("joint", 0)
        self.assertEqual(path.attributes, dict(intellect=1))
        self.assertEqual(path.prerequisites, dict(left=1, right=1, base=2))
        self.assertEqual(path.total_sp, 5)
        self.assertNotIn("body", self.catalog.requirements("joint", 3))
        self.assertEqual(self.catalog.requirements("joint", 10), dict(left=1, right=1, body=1))
        self.assertEqual(self.catalog.requirements("left", 10), dict(base=4))

    def test_entry_and_unlearned(self):
        self.assertEqual(self.catalog.shortfalls("joint", 0, {}, dict(left=0)), {
            "left": dict(current=0, required=1), "right": dict(current=None, required=1)})
        self.assertEqual(self.catalog.shortfalls("right", 1, {}, dict(base=1)),
                         dict(base=dict(current=1, required=2)))
        for level in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                self.catalog.requirements("joint", level)

    def test_publication_rejects_bad_references_and_cycles(self):
        validate = DOCUMENT_VALIDATORS["config.knowledge.index"]
        for change in (dict(knowledgeId="left"), dict(knowledgeId="body"),
                       dict(entryRequirements=dict(missing=1)), dict(entryRequirements=dict(left=1)),
                       dict(entryRequirements=dict(left=True)), dict(growthRequirements=dict(body="bad"))):
            source = deepcopy(self.source)
            source["definitions"][0].update(change)
            with self.assertRaises(ValueError):
                validate(source)
