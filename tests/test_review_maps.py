import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import review_maps


class ReviewMapsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "maps"
        self.source.mkdir()
        self.field = self.source / "field.yaml"
        self.field.write_text("field: old")
        digest = hashlib.sha256(self.field.read_bytes()).hexdigest()
        self.lock = self.root / "map-data.lock.yaml"
        self.lock.write_text("schema_version: 1\nrepository: slime-assets\nfiles:\n"
                             f"- path: assets/maps/field.yaml\n  sha256: {digest}\n")
        self.cache = self.root / "cache"

    def prepare(self):
        return review_maps.prepare_snapshot(self.source, self.lock, self.cache)

    def test_copy_race_leaves_no_bundle(self):
        for changed in (self.field, self.lock):
            original = changed.read_bytes()

            def change_after_copy(source, target):
                shutil.copyfile(source, target)
                changed.write_text("changed")

            with patch.object(review_maps, "copyfile", change_after_copy):
                with self.assertRaises(ValueError):
                    self.prepare()
            self.assertFalse(list(self.cache.iterdir()))
            changed.write_bytes(original)

    def test_reuse_rechecks_content(self):
        directory = self.prepare()
        self.assertEqual(directory, self.prepare())
        (directory / "assets/maps/field.yaml").write_text("bad")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_review_and_default_paths_in_new_processes(self):
        directory = self.prepare()
        self.field.write_text("field: new")
        self.lock.write_text("new lock")
        env = dict(os.environ, SLIME_MAP_ASSET_ROOT=str(self.source))
        env.pop("SLIME_REVIEW_MAP_SNAPSHOT", None)
        script = """from app.map_asset_source import MAP_ASSET_ROOT_DIRECTORY, MAP_LOCK_NAME
from app.content_release import release_source
print((MAP_ASSET_ROOT_DIRECTORY / 'field.yaml').read_text())
print(release_source(MAP_LOCK_NAME))"""
        for expected, lock in (("field: new", Path.cwd() / self.lock.name),
                               ("field: old", directory / self.lock.name)):
            output = subprocess.check_output([sys.executable, "-c", script], text=True, env=env)
            self.assertEqual(output.splitlines(), [expected, str(lock)])
            env["SLIME_REVIEW_MAP_SNAPSHOT"] = str(directory)
