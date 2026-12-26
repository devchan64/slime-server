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


class EditorPackageTests(TestCase):
    def test_invalid_release_name_is_rejected_before_opening_archive(self):
        from app.monster_editor import registration_package

        with self.assertRaisesRegex(ValueError, "발행 지문"):
            registration_package(Path("."), Path("."), dict(baseline="../other"))

    def test_archive_must_match_published_baseline(self):
        from tempfile import TemporaryDirectory
        from app.content_release import publish
        from app.monster_editor import registration_package

        with TemporaryDirectory() as folder:
            root = Path(folder)
            archive = publish({"sample.yaml": b"sample"}, root)
            with self.assertRaisesRegex(ValueError, "편집 발행본"):
                registration_package(root, root, dict(baseline=archive.stem, published=None))
