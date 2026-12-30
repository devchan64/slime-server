import unittest
from contextlib import nullcontext
from unittest.mock import patch

from app import postgres_game_combat as combat
from app import postgres_game_story as story
from app.rule_errors import RuleError


class StoryArenaDiagnostics(unittest.TestCase):
    def setUp(self):
        self.field = dict(name="meadow", arenas=["yard"], lock="current")
        self.encounter = dict(mapId="meadow", battlefieldId="yard", account="private")
        snapshot = patch.object(combat, "open_verified_map_read_snapshot",
                                return_value=nullcontext((None, "current")))
        snapshot.start()
        self.addCleanup(snapshot.stop)

    def check_failure(self, reason, message):
        with self.assertLogs(story.__name__, level="WARNING") as logs:
            with self.assertRaises(RuleError) as caught:
                story.story_battlefield(self.field, self.encounter)
        error = caught.exception
        self.assertEqual((error.code, error.status, error.message), ("WORLD_UNAVAILABLE", 409, message))
        self.assertEqual([record.getMessage() for record in logs.records],
                         [f"story_battlefield reason={reason} map=meadow battlefield=yard"])

    def test_unregistered(self):
        self.field["arenas"] = ["other"]
        self.check_failure("unregistered", "스토리 지정 전장이 현재 맵에 등록되지 않았습니다.")

    def test_fixed_scene_does_not_expand_normal_encounters(self):
        with patch.dict(story._FIXED_SCENE_ARENAS, {"episode": ("meadow", "tower")}), \
             patch.object(story, "arena") as arena:
            encounter = dict(mapId="meadow", battlefieldId="tower")
            story.story_battlefield(self.field, encounter, scene_id="episode")
            arena.assert_called_once_with(self.field, "tower", fixed=True)
            story.story_battlefield(self.field, {}, scene_id="episode")
            arena.assert_called_with(self.field, "yard")
            self.assertEqual(self.field["arenas"], ["yard"])
            with self.assertLogs(story.__name__, level="WARNING"):
                for scene, target in [(None, encounter), ("other", encounter),
                                      ("episode", dict(encounter, mapId="other")),
                                      ("episode", dict(encounter, battlefieldId="unknown"))]:
                    with self.assertRaises(RuleError):
                        story.story_battlefield(self.field, target, scene_id=scene)
            self.assertEqual(arena.call_count, 2)

    def test_empty_list(self):
        self.field["arenas"] = []
        self.check_failure("no_arenas", "현재 맵에 전장이 없습니다.")

    def test_stale_lock_for_default_arena(self):
        self.field["lock"] = "old"
        self.encounter.pop("battlefieldId")
        self.check_failure("lock_changed", "맵 잠금이 변경되었습니다.")

    def test_invalid_layout_does_not_log_error_details(self):
        raw = {combat.OBSTACLE_LAYOUT: combat.EXPLICIT_LAYOUT}
        with patch.object(combat, "read_verified_map_source_document", return_value=dict(data=raw)), \
             patch.object(combat, "validate_explicit_field", side_effect=ValueError("private")):
            self.check_failure("validation_failed", "private")

    def test_valid_selection(self):
        with self.assertNoLogs(story.__name__, level="WARNING"), patch.object(story, "arena") as arena:
            self.assertIs(story.story_battlefield(self.field, self.encounter), arena.return_value)
            arena.assert_called_once_with(self.field, "yard", fixed=True)
            self.assertIs(story.story_battlefield(self.field, {}), arena.return_value)
            arena.assert_called_with(self.field, "yard")


class ArenaSnapshotExit(unittest.TestCase):
    def test_lock_replaced_during_read(self):
        from app import map_asset_source as source

        original = source.MAP_ASSET_LOCK_PATH.read_bytes()
        field = dict(name="meadow", arenas=["yard"], lock=original)
        with patch.object(source, "read_map_asset_lock_bytes", side_effect=[original, original + b"\n"]), \
             patch.object(combat, "read_verified_map_source_document", return_value=dict(data={})), \
             patch.object(combat, "surface") as surface, \
             self.assertLogs(story.__name__, level="WARNING") as logs, \
             self.assertRaises(combat.ArenaLockChanged) as caught:
            story.story_battlefield(field, {})
        surface.assert_not_called()
        self.assertIsNone(source.CURRENT_MAP_READ_CONTEXT.get())
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "WORLD_UNAVAILABLE")
        self.assertIn("reason=lock_changed map=meadow battlefield=yard", logs.output[0])

    def test_unrelated_read_error_is_not_a_lock_change(self):
        with patch.object(combat, "open_verified_map_read_snapshot", return_value=nullcontext((None, "current"))), \
             patch.object(combat, "read_verified_map_source_document", side_effect=ValueError("invalid source")), \
             self.assertRaisesRegex(ValueError, "invalid source"):
            combat.arena(dict(lock="current"), "yard")
