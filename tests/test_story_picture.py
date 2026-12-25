import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.story_live import LiveRelease
from app.story_picture import publish
from app.story_release import RELEASE


class PictureTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "story.json"
        doc = json.loads(RELEASE.read_bytes())
        self.base = "cs-garam-ep01-art-006"
        old = self.base + "-v1"
        self.target = self.base + "-main"
        key = next(k for k in doc["assets"] if k.startswith(self.base + "-"))
        record = doc["assets"].pop(key)
        record["path"] = "assets/story/illustrations/" + old + ".webp"
        record["sha256"] = "a" * 64
        doc["assets"][old] = record
        for scene in doc["scenes"].values():
            for pic in scene.get("pictures", {}).values():
                if pic["asset"] == key:
                    pic["asset"] = old
        self.path.write_text(json.dumps(doc))
        mid = "image.backend.story." + self.base
        name = "assets/story/illustrations/" + self.target + ".webp"
        self.image = self.root / name
        self.image.parent.mkdir(parents=True)
        self.image.write_bytes(b"picture")
        digest = sha256(b"picture").hexdigest()
        self.palette = self.root / "palette.yaml"
        self.palette.write_text(json.dumps({"data": {"images": {"example": {
            "managementId": mid, "version": "main", "replacedRequests": {old: "a" * 64}}}}}))
        locks = self.root / "locks.yaml"
        locks.write_text(json.dumps({"data": {mid + "@main": [name, digest]}}))
        catalog = self.root / "catalog.yaml"
        catalog.write_text(json.dumps({"registrations": [
            {"managementId": mid, "version": "main", "path": name, "sha256": digest}]}))
        self.args = (self.target, self.palette, locks, catalog, self.root)

    def test_preview_apply_reload_and_repeat(self):
        live = LiveRelease(self.path)
        before = live()
        self.assertTrue(publish(*self.args, release=self.path)[0])
        self.assertIs(live(), before)
        publish(*self.args, apply=True, release=self.path)
        with patch("app.story_live.story_root", return_value=self.root):
            self.assertIn(self.target, live()[0]["assets"])
        self.assertFalse(publish(*self.args, apply=True, release=self.path)[0])

    def test_bad_image_and_stale_history_are_not_published(self):
        before = self.path.read_bytes()
        self.image.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "해시 불일치"):
            publish(*self.args, apply=True, release=self.path)
        self.palette.write_text(self.palette.read_text().replace("a"*64, "b"*64))
        with self.assertRaisesRegex(ValueError, "교체 이력"):
            publish(*self.args, apply=True, release=self.path)
        self.assertEqual(before, self.path.read_bytes())

    def test_invalid_replacement_keeps_last_good_release(self):
        live = LiveRelease(self.path)
        before = live()
        publish(*self.args, apply=True, release=self.path)
        self.image.write_bytes(b"wrong")
        with patch("app.story_live.story_root", return_value=self.root), self.assertLogs("app.story_live"):
            self.assertIs(live(), before)
        self.image.write_bytes(b"picture")
        with patch("app.story_live.story_root", return_value=self.root), patch("app.story_live.monotonic", return_value=float("inf")):
            self.assertIn(self.target, live()[0]["assets"])
