from pathlib import Path
from unittest import TestCase

from app.region_registration import RegionAdditions, prepare_region_documents, require_additions


class RegionRegistrationTests(TestCase):
    def test_existing_entries_are_preserved_and_new_set_must_match(self):
        before = {"old": {"value": 1}}
        additions = frozenset({"new"})
        valid = before | {"new": {"value": 2}}
        require_additions(before, valid, additions)
        for candidate in (before, {"new": {}}, valid | {"old": {}}, valid | {"extra": {}}):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                require_additions(before, candidate, additions)

    def test_shared_city_field_rejected_before_reading_files(self):
        scope = RegionAdditions(frozenset({"town"}), frozenset({"town"}), frozenset())
        with self.assertRaises(ValueError):
            prepare_region_documents({}, Path("."), scope)
