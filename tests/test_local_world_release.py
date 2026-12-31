from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import yaml

from app import local_world_release as release
from app.world_staff_editor import INDEX


class LocalWorldReleaseTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, release.LOCAL_DATABASE, DB_USER="slime_dev_api"))
        self.path = self.root / release.SETTINGS
        self.path.parent.mkdir(parents=True)
        staff = dict(name="연습용 스태프", englishName="Training staff", description="훈련용",
                     slot="main_hand", category="staff", version=1, weightG=500, maxDurability=20,
                     referencePriceP=0, statBonus=dict(attackFlat=0, defenseFlat=0))
        digest = sha256(json.dumps(staff, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.settings = dict(worldId="main", worldSeasonId="first", worldSeasonStartsAt=1798383600,
                             worldSeasonPolicyVersion=1, starter=staff, starterSha256=digest)
        self.files = {release.SERIES_FILE: b'{"serviceStatus":"PREPARING"}', INDEX: b'data: {}'}

    def test_scope_and_originals(self):
        apply = release.apply_local_world
        self.assertIs(apply(self.root, self.files), self.files)
        release.local_settings.cache_clear()
        self.path.write_text(json.dumps(self.settings))
        for key in (*release.LOCAL_DATABASE, release.ROLE):
            with patch.dict(os.environ, {key: "other"}):
                self.assertIs(apply(self.root, self.files), self.files)
        opened = apply(self.root, self.files)
        self.assertEqual(json.loads(opened[release.SERIES_FILE])["serviceStatus"], "OPEN")
        self.assertEqual(yaml.safe_load(opened[INDEX])["data"]["worldStarterEquipment"]["training-staff"],
                         self.settings["starter"])
        self.assertEqual(self.files[INDEX], b'data: {}')
        self.assertEqual(json.loads(self.files[release.SERIES_FILE])["serviceStatus"], "PREPARING")

    def test_valid_digest_does_not_authorize_invalid_equipment(self):
        staff = self.settings["starter"] | {"referencePriceP": 1}
        digest = sha256(json.dumps(staff, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.path.write_text(json.dumps(self.settings | dict(starter=staff, starterSha256=digest)))
        with self.assertRaisesRegex(ValueError, "referencePriceP"):
            release.apply_local_world(self.root, self.files)
        self.assertEqual(self.files[INDEX], b'data: {}')
        self.assertEqual(json.loads(self.files[release.SERIES_FILE])["serviceStatus"], "PREPARING")

    def test_reject_invalid_digest_or_start(self):
        for change in (dict(starterSha256="bad"), dict(worldSeasonStartsAt=1)):
            self.path.write_text(json.dumps(self.settings | change))
            with self.assertRaises(ValueError):
                release.apply_local_world(self.root, self.files)
