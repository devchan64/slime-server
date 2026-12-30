"""공개 가람편 호송 명령과 이전 저장의 출발 위치를 확인한다."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from contextlib import ExitStack

from app.application import travel
from app import world_commands, story_continuation

from app import postgres_game_story as story, story_escort
from app.rule_errors import RuleError
from app.story_engine import start_story_playback


class EscortTest(TestCase):
    def setUp(self):
        scene = "CS-GARAM-SC0251"
        _, graphs = story.release()
        state = start_story_playback(graphs[scene], scene)
        self.data = dict(achievementSeasonId="initial", lastMapId="crystal-cut",
                         position=dict(column=15, row=16),
                         garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
        self.step = story.view(self.data)
        self.body = SimpleNamespace(action="return", stepRequestId=self.step["requestId"])

    def test_return_and_replay(self):
        self.assertEqual(self.step["region"]["position"], dict(mapId="crystal-cut", column=15, row=16))
        self.assertIn("바람매듭", self.step["label"])
        self.assertTrue(story_escort.requested(self.data, self.body, story.view))
        story.act(None, dict(data=self.data), dict(name="crystal-cut"), self.body, 1)
        self.assertEqual(story.view(self.data)["stepId"], "s02")
        with self.assertRaises(RuleError):
            story_escort.requested(self.data, self.body, story.view)

    def test_wrong_position_and_stale_request(self):
        self.data["position"]["row"] = 15
        before = deepcopy(self.data)
        with self.assertRaises(RuleError):
            story.act(None, dict(data=self.data), dict(name="crystal-cut"), self.body, 1)
        self.body.stepRequestId = None
        with self.assertRaises(RuleError):
            story_escort.requested(self.data, self.body, story.view)
        self.assertEqual(before, self.data)

    def test_existing_arrival_and_other_scene(self):
        self.data["lastMapId"] = "windknot"
        self.assertFalse(story_escort.requested(self.data, self.body, story.view))
        self.assertEqual(story.view(self.data)["region"]["position"], dict(mapId="windknot", column=18, row=10))
        self.assertFalse(story_escort.requested({}, self.body, story.view))

    def test_channel_closure_then_success(self):
        self.data.update(mode="FIELD", version=1)
        self.data["garamPlayback"]["completedScenes"] = [story_continuation.SECOND_END]
        player = dict(id="p", data=self.data, channel="crystal-cut", epoch=1, head=7, active=False)
        maps = {"crystal-cut": dict(name="crystal-cut", view={"name": "출발"}),
                "windknot": dict(name="windknot", cells={(18, 10)}, town=True)}
        rows = [dict(id=name, data=dict(status="OPEN", mapDefinitionId=name), map_definition_id=name)
                for name in maps]
        self.body.requestId = "escort-1"
        self.body.expectedVersion = 1
        self.body.model_dump_json = lambda: "{}"
        with ExitStack() as stack:
            def mock(name):
                return stack.enter_context(patch("app." + name))
            db = mock("application.travel.connect").return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = dict(map_definition_id="crystal-cut")
            db.execute.return_value.fetchall.return_value = rows
            mock("application.travel.lock_roster").return_value = ({}, player, [])
            mock("application.travel.previous_command").return_value = None
            mock("application.travel.database_time").return_value = 1
            mock("application.travel.world_fields.for_player").return_value = maps
            for name in ("require_season_action", "account_field_points.require_field_action",
                         "account_field_points.for_command", "season_goals.visit"):
                mock("application.travel." + name)
            mock("postgres_game_recovery.settle")
            mock("postgres_game_recovery.sync_town")
            seat = mock("postgres_game_population.check_seat")
            save = mock("application.travel.save_story_or_travel")
            before = deepcopy(player)
            rows[1]["data"]["status"] = "CLOSED"
            with self.assertRaises(RuleError):
                travel.execute("token", maps, self.body, world_commands.STORY)
            save.assert_not_called()
            self.assertEqual(player, before)
            rows[1]["data"]["status"] = "OPEN"
            travel.execute("token", maps, self.body, world_commands.STORY)
            seat.assert_called_once_with(db, "windknot", 1)
            save.assert_called_once()
            self.assertEqual(player["channel"], "windknot")
            self.assertEqual(self.data["lastMapId"], "windknot")
            self.assertEqual(self.data["position"], dict(column=18, row=10))
            self.assertEqual(story.view(self.data)["stepId"], "s02")
