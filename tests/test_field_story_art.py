from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from app import field_story_art as art


class FieldArtTests(TestCase):
    def test_publish_checks_files_and_ambiguous_scenes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "ledger/catalog/story-s.yaml"
            catalog.parent.mkdir(parents=True)
            file = root / "assets/story/illustrations/sample/sample-main.webp"
            file.parent.mkdir(parents=True)
            file.write_bytes(b"demo")
            row = dict(source=dict(story="sample", scene="one"), version="main",
                       managementId="image.backend.story.sample", path=str(file.relative_to(root)),
                       sha256=sha256(b"demo").hexdigest())
            books = dict(sample=dict(scenes={"one": {}}))
            catalog.write_text(json.dumps(dict(registrations=[row])))
            self.assertEqual(art.build_lock(root, books)["bindings"]["sample"]["one"], "sample-main")
            file.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                art.build_lock(root, books)
            file.write_bytes(b"demo")
            catalog.write_text(json.dumps(dict(registrations=[row, row])))
            with self.assertRaises(ValueError):
                art.build_lock(root, books)
            catalog.write_text(json.dumps(dict(registrations=[dict(row, path="../sample-main.webp")])))
            with self.assertRaises(ValueError):
                art.build_lock(root, books)
