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
