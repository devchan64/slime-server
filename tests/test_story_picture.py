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

    def test_image_and_alt_reload_together_without_changing_worker_compatibility(self):
        from app.worker_release_status import STORY_PATH, worker_fingerprint
        live = LiveRelease(self.path)
        before = live()
        original = worker_fingerprint({STORY_PATH: self.path.read_bytes()})
        alt = "물길을 따라 이어지는 흙길"
        publish(*self.args, release=self.path, alt=alt)
        self.assertIs(live(), before)
        with patch("app.story_live.story_root", return_value=self.root):
            for text in (alt, "갈대 옆으로 이어지는 길"):
                uses, _ = publish(*self.args, apply=True, release=self.path, alt=text)
                scene, key = uses[0]
                picture = live()[0]["scenes"][scene]["pictures"][key]
                self.assertEqual((picture["asset"], picture["alt"]), (self.target, text))
                self.assertEqual(worker_fingerprint({STORY_PATH: self.path.read_bytes()}), original)
                self.assertFalse(publish(*self.args, apply=True, release=self.path, alt=text)[0])

    def test_blank_alt_is_not_published(self):
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "대체 설명"):
            publish(*self.args, apply=True, release=self.path, alt="  ")
        self.assertEqual(self.path.read_bytes(), original)

    def test_alt_does_not_allow_script_changes(self):
        from app.worker_release_status import STORY_PATH, worker_fingerprint
        live = LiveRelease(self.path)
        before = live()
        original = worker_fingerprint({STORY_PATH: self.path.read_bytes()})
        uses, _ = publish(*self.args, apply=True, release=self.path, alt="수로")
        doc = json.loads(self.path.read_bytes())
        doc["scenes"][uses[0][0]]["script"]["title"] += " 변경"
        self.path.write_text(json.dumps(doc))
        self.assertNotEqual(worker_fingerprint({STORY_PATH: self.path.read_bytes()}), original)
        with self.assertLogs("app.story_live") as log:
            self.assertIs(live(), before)
        self.assertIn("삽화 외 장면 변경", log.output[0])

    def test_same_main_new_bytes_and_description(self):
        publish(*self.args, apply=True, release=self.path)
        live = LiveRelease(self.path)
        original = live()[0]["assets"][self.target]["sha256"]
        new = sha256(b"new picture").hexdigest()
        self.image.write_bytes(b"new picture")
        for path in self.args[2:4]:
            path.write_text(path.read_text().replace(original, new))
        data = json.loads(self.palette.read_bytes())
        data["data"]["images"]["example"]["previousSha256"] = [original]
        self.palette.write_text(json.dumps(data))
        uses, _ = publish(*self.args, apply=True, release=self.path, alt="새 그림")
        with patch("app.story_live.story_root", return_value=self.root):
            doc = live()[0]
        scene, key = uses[0]
        self.assertEqual(doc["assets"][self.target]["sha256"], new)
        self.assertEqual(doc["scenes"][scene]["pictures"][key]["alt"], "새 그림")

    def test_shared_picture_rejects_bulk_alt_change(self):
        from app.story_picture import update_alt
        picture = {"asset": self.target, "alt": "기존 설명"}
        doc = {"scenes": {"one": {"pictures": {"a": picture, "b": dict(picture)}}}}
        with self.assertRaisesRegex(ValueError, "한 건"):
            update_alt(doc, self.target, "일괄 변경")
        self.assertEqual(picture["alt"], "기존 설명")

    def test_opening_image_change_requires_restart(self):
        from app.worker_release_status import STORY_PATH, worker_fingerprint
        live = LiveRelease(self.path)
        before = live()
        original = worker_fingerprint({STORY_PATH: self.path.read_bytes()})
        doc = json.loads(self.path.read_bytes())
        opening = doc["scenes"]["opening"]["script"]["steps"]
        key = next(step["asset"] for step in opening if step["op"] == "show")
        doc["assets"][key]["sha256"] = sha256(b"changed opening").hexdigest()
        self.path.write_text(json.dumps(doc))
        self.assertNotEqual(worker_fingerprint({STORY_PATH: self.path.read_bytes()}), original)
        with self.assertLogs("app.story_live") as log:
            self.assertIs(live(), before)
        self.assertIn("삽화 외 장면 변경", log.output[0])

    def test_alt_change_preserves_full_release_verification(self):
        from app.content_release import fingerprint
        from app.worker_release_status import STORY_PATH, worker_fingerprint
        publish(*self.args, apply=True, release=self.path)
        before = {STORY_PATH: self.path.read_bytes()}
        publish(*self.args, apply=True, release=self.path, alt="강가의 이정표")
        after = {STORY_PATH: self.path.read_bytes()}
        self.assertNotEqual(fingerprint(before), fingerprint(after))
        self.assertEqual(worker_fingerprint(before), worker_fingerprint(after))
        self.assertNotEqual(worker_fingerprint(before), worker_fingerprint(after | {"config/example.yaml": b"changed"}))
