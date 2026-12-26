from pathlib import Path
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from app.content_release import approved_ledger, collect, fingerprint, matches_baseline, publish


class PublicationTests(TestCase):
    def test_story_layout_compatibility(self):
        from app.worker_release_status import worker_fingerprint

        files = collect()
        current = "ledger/story/garam-main.json"
        legacy = "story/garam-main.json"
        self.assertNotIn(legacy, files)
        self.assertNotIn(current, json.loads(files["deploy/game-ledger.json"]))
        previous = files.copy()
        previous[legacy] = previous.pop(current)
        baseline = fingerprint(previous)
        self.assertNotEqual(baseline, fingerprint(files))
        self.assertTrue(matches_baseline(files, baseline))
        self.assertFalse(matches_baseline(files | {current: b"changed"}, baseline))
        self.assertFalse(matches_baseline(files | {"another.yaml": b"changed"}, baseline))
        with self.assertRaisesRegex(ValueError, "중복"):
            worker_fingerprint(files | {legacy: files[current]})

    def test_repeat_and_conflict(self):
        files = collect()
        with TemporaryDirectory() as folder:
            target = publish(files, Path(folder))
            self.assertEqual(publish(files, Path(folder)), target)
            with ZipFile(target) as bundle:
                self.assertEqual(set(bundle.namelist()), set(files))
                self.assertFalse(any("sponsor" in key for key in bundle.namelist()))
            target.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                publish(files, Path(folder))
            self.assertEqual(target.read_bytes(), b"changed")

    def test_unapproved_inputs(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "deploy").mkdir()
            (root / "ledger").mkdir()
            (root / "deploy/game-ledger.json").write_text(json.dumps({"ledger/ok.yaml": "config.test"}))
            path = root / "ledger/ok.yaml"
            path.write_text("managementId: config.test\ndata: {}")
            self.assertEqual(len(approved_ledger(root)), 1)
            story = root / "ledger/story/garam-main.json"
            story.parent.mkdir()
            story.write_text("{}")
            self.assertEqual(len(approved_ledger(root)), 1)
            extra = story.with_name("draft.json")
            extra.write_text("{}")
            with self.assertRaisesRegex(ValueError, "목록"):
                approved_ledger(root)
            extra.unlink()
            story.unlink()
            story.symlink_to(path)
            with self.assertRaisesRegex(ValueError, "링크"):
                approved_ledger(root)
            story.unlink()
            path.write_text("managementId: config.other\ndata: {}")
            with self.assertRaisesRegex(ValueError, "관리 ID"):
                approved_ledger(root)
            (root / "ledger/extra.yaml").write_text("data: {}")
            with self.assertRaisesRegex(ValueError, "목록"):
                approved_ledger(root)
