from pathlib import Path
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from app.content_release import approved_ledger, collect, publish


class PublicationTests(TestCase):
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
            path.write_text("managementId: config.other\ndata: {}")
            with self.assertRaisesRegex(ValueError, "관리 ID"):
                approved_ledger(root)
            (root / "ledger/extra.yaml").write_text("data: {}")
            with self.assertRaisesRegex(ValueError, "목록"):
                approved_ledger(root)
