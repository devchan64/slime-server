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
        self.check_transfer("crystal-cut", "windknot", (18, 10), True, "s02")

    def test_archive_and_ruins_transfers(self):
        for number, origin, departure, target, arrival, town, next_step in (
            (274, "broken-quarry", (14, 14), "jaeul", (8, 10), True, "compare"),
            (278, "jaeul-road", (22, 12), "broken-quarry", (18, 23), False, "sign"),
        ):
            with self.subTest(scene=number):
                scene = f"CS-GARAM-SC{number:04d}"
                graph = story.release()[1][scene]
                state = start_story_playback(graph, scene)
                self.data = dict(achievementSeasonId="initial", lastMapId=origin, fp=10, position=dict(column=departure[0], row=departure[1]),
                                 garamPlayback=dict(sceneId=scene, choices={"CS-GARAM-SC0260/role":"tools"}, checkpoint=state.save_story_checkpoint()))
                for _ in range(100):
                    step = story.view(self.data)
                    if step["op"] == "complete":
                        break
                    if step["op"] == "battle":
                        story.advance(self.data, "battle", "victory")
                    else:
                        story.advance(self.data, "continue" if step["status"] == "WAIT_INPUT" else "approved")
                self.assertIn("0 FP", step["objective"])
                self.assertEqual(step["region"]["position"], dict(mapId=origin, **self.data["position"]))
                self.body = SimpleNamespace(action="CONFIRM", stepRequestId="stale")
                with self.assertRaises(RuleError):
                    story_escort.requested(self.data, self.body, story.view)
                self.body.stepRequestId = step["requestId"]
                self.data["position"]["column"] += 1
                with self.assertRaises(RuleError):
                    story.act(None, dict(data=self.data), dict(name=origin), self.body, 1)
                self.data["position"]["column"] -= 1
                self.check_transfer(origin, target, arrival, town, next_step)
                self.assertEqual(self.data["garamPlayback"]["sceneId"], f"CS-GARAM-SC{number+1:04d}")
                self.assertFalse(story_escort.requested(self.data, self.body, story.view))
                self.assertEqual(self.data["fp"], 10)

    def check_transfer(self, origin, target, arrival, town, next_step):
        self.data.update(mode="FIELD", version=1)
        self.data["garamPlayback"]["completedScenes"] = [story_continuation.SECOND_END]
        player = dict(id="p", data=self.data, channel=origin, epoch=1, head=7, active=False)
        maps = {origin: dict(name=origin, view={"name": "출발"}),
                target: dict(name=target, cells={arrival}, town=town)}
        rows = [dict(id=name, data=dict(status="OPEN", mapDefinitionId=name), map_definition_id=name)
                for name in maps]
        self.body.requestId = "escort-1"
        self.body.expectedVersion = 1
        self.body.model_dump_json = lambda: "{}"
        with ExitStack() as stack:
            def mock(name):
                return stack.enter_context(patch("app." + name))
            db = mock("application.travel.connect").return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = dict(map_definition_id=origin)
            db.execute.return_value.fetchall.return_value = rows
            mock("application.travel.lock_roster").return_value = ({}, player, [])
            previous = mock("application.travel.previous_command")
            previous.return_value = None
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
            seat.assert_called_once_with(db, target, 1)
            save.assert_called_once()
            self.assertEqual(player["channel"], target)
            self.assertEqual(self.data["lastMapId"], target)
            self.assertEqual(self.data["position"], dict(column=arrival[0], row=arrival[1]))
            self.assertEqual(story.view(self.data)["stepId"], next_step)
            saved = deepcopy(player)
            previous.return_value = {"result": {"mapId": target}}
            replay = mock("application.travel.replay_state")
            travel.execute("token", maps, self.body, world_commands.STORY)
            replay.assert_called_once_with(player, {"mapId": target})
            self.assertEqual(player, saved)
            seat.assert_called_once()
            save.assert_called_once()
