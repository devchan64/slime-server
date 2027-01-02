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


class SpawnSplitTests(TestCase):
    def test_only_one_random_symbol_can_change_species(self):
        from app.monster_registration import validate_spawn_registration

        old = dict(id="group", encounterId="rabbit", disposition="PASSIVE",
                   placement=dict(type="RANDOM", count=3, radius=4))
        smaller = dict(old, placement=dict(old["placement"], count=2))
        added = dict(old, id="new", encounterId="scarecrow", placement=dict(old["placement"], count=1))
        self.assertFalse(validate_spawn_registration([old], [old, added], "scarecrow"))
        self.assertTrue(validate_spawn_registration([old], [smaller, added], "scarecrow"))
        for bad in [dict(added, disposition="AGGRESSIVE"), dict(added, id="group"),
                    dict(added, placement=dict(added["placement"], count=True)),
                    dict(added, placement=dict(added["placement"], radius=7))]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_spawn_registration([old], [smaller, bad], "scarecrow")
        with self.assertRaises(ValueError):
            validate_spawn_registration([old], [dict(smaller, id="moved"), added], "scarecrow")


class LedgerRetirementTests(TestCase):
    def test_retirement_requires_matching_approval_list_before_db_access(self):
        from app.monster_editor import register_documents

        name = "ledger/example.yaml"
        approval = "deploy/game-ledger.json"
        files = {name: b"example", approval: b'{"ledger/example.yaml":"config.example"}'}
        for changes in ({}, {approval: b"{}", name: b"changed"}, {approval: b'{"extra":"other"}'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "폐기"):
                register_documents(None, {"revision": 0}, files, changes, retired=frozenset({name}))
