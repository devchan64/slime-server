from pathlib import Path
from unittest import TestCase

from app.monster_registration import registration_paths, validate_additions


class MonsterRegistrationTests(TestCase):
    def test_add_only_requested_species(self):
        before = dict(version=1, includes=dict(monsters=dict(slime="original")))
        after = dict(version=1, includes=dict(monsters=dict(slime="original", snail="new")))
        validate_additions(before, after, ("includes", "monsters"), {"snail"})
        for candidate in [
            dict(after, version=2),
            dict(version=1, includes=dict(monsters=dict(snail="new"))),
            dict(version=1, includes=dict(monsters=dict(slime="changed", snail="new"))),
            dict(version=1, includes=dict(monsters=dict(slime="original", extra="unexpected"))),
        ]:
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                validate_additions(before, candidate, ("includes", "monsters"), {"snail"})

    def test_reject_path_before_reading(self):
        for species, field in [("../snail", "trail"), ("snail", "../trail")]:
            with self.assertRaises(ValueError):
                registration_paths(Path("."), species, field)
