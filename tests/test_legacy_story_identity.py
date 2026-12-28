import unittest
from unittest.mock import patch

from app import story_codes
from app.story_engine import legacy


class LegacyStoryIdentityTest(unittest.TestCase):
    beats = [["화자", "첫 대사"], ["화자", "두 번째 대사"]]

    def test_same_scene_and_beats_keep_each_story_identity(self):
        old, _ = legacy.compile_legacy_beats("shared", self.beats)
        garam, _ = legacy.compile_legacy_beats("shared", self.beats, story_id="CS-GARAM")
        other, _ = legacy.compile_legacy_beats("shared", self.beats, story_id="OTHER")
        self.assertEqual(old.digest, garam.digest)
        self.assertEqual(old.header["storyId"], "CS-GARAM")
        self.assertEqual(other.header["storyId"], "OTHER")
        self.assertNotEqual(old.digest, other.digest)

    def test_cursor_passes_source_id_without_changing_cursor_format(self):
        progress = dict(sceneId="shared", storyId="OTHER", beatIndex=0)
        with patch.object(legacy, "advance_story_playback", wraps=legacy.advance_story_playback) as advance:
            cursor = legacy.advance_legacy_cursor(progress, self.beats, story_codes.ACTION_CONTINUE)
        self.assertEqual(advance.call_args.args[0].header["storyId"], "OTHER")
        self.assertEqual(cursor, (1, None, 0, False))

    def test_invalid_explicit_identity_does_not_fall_back_to_garam(self):
        for invalid in (None, " ", 1):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                legacy.compile_legacy_beats("shared", self.beats, story_id=invalid)
