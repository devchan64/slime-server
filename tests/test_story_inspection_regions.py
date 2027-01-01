"""도착 지점이 추가된 조사에서 기존 저장과 새 진입을 함께 검증한다."""
import json
from unittest import TestCase

from app import postgres_game_story as story
from app.rule_errors import RuleError
from app.story_engine import start_story_playback
from tests.test_story_inspection import FINISH, submit

SCENE = "CS-GARAM-SC0402"
FIELD = "dawn-overlook"
LOOK = "look"


def arrival(column):
    graph = story.release()[1][SCENE]
    checkpoint = start_story_playback(graph, SCENE).save_story_checkpoint()
    return dict(achievementSeasonId="initial", lastMapId=FIELD, position=dict(column=column, row=10),
                garamPlayback=dict(sceneId=SCENE, checkpoint=checkpoint, choices={}))


class InspectionRegionTests(TestCase):
    def test_both_arrivals_can_resume_and_finish_the_same_inspection(self):
        for column in (14, 16):
            with self.subTest(column=column):
                data = arrival(column)
                view = story.view(data)
                self.assertEqual(view["region"]["position"], dict(mapId=FIELD, column=14, row=10))
                submit(data, view["requestId"], LOOK)
                saved = json.dumps(data)
                restored = json.loads(saved)
                result = story.view(restored)
                self.assertEqual(result["action"], FINISH)
                self.assertEqual(result["region"], view["region"])
                self.assertEqual(json.dumps(restored), saved)
                submit(restored, result["requestId"], FINISH)
                self.assertEqual(story.view(restored)["stepId"], "s02")

    def test_intermediate_cell_and_other_map_cannot_inspect_or_finish(self):
        for field, column in ((FIELD, 15), ("wind-hills", 14)):
            for action in (LOOK, FINISH):
                with self.subTest(field=field, column=column, action=action):
                    data = arrival(16)
                    if action == FINISH:
                        submit(data, story.view(data)["requestId"], LOOK)
                    data["position"]["column"] = column
                    data["lastMapId"] = field
                    saved = json.dumps(data)
                    with self.assertRaises(RuleError):
                        submit(data, story.view(data)["requestId"], action)
                    self.assertEqual(json.dumps(data), saved)
