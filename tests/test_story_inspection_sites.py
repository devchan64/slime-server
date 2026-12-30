"""분산 조사에서 이동 예약과 조사 완료를 구분하고 구판 저장을 복원한다."""
import json
from itertools import permutations
from unittest import TestCase

from app import postgres_game_story as story
from app.rule_errors import RuleError
from app.story_engine import StoryPlaybackState
from tests.test_story_inspection import FINISH, submit

SCENE = "CS-GARAM-SC0312"
SITES = {"depth": (17, 16), "stone": (19, 14), "water": (17, 19)}
MAP = "root-trail"


def point(site):
    column, row = SITES[site]
    return dict(column=column, row=row)


def resume(data):
    return json.loads(json.dumps(data))


class SiteInspectionTests(TestCase):
    def setUp(self):
        doc, graphs = story.release()
        positions = doc["scenes"][SCENE]["bindings"]["positions"]
        for site in SITES:
            self.assertEqual(positions["inspection-" + site], dict(mapId=MAP, **point(site)))
        state = StoryPlaybackState(SCENE, graphs[SCENE].digest, "depth", sequence=1)
        self.data = dict(achievementSeasonId="initial", lastMapId=MAP, position=point("depth"),
                         garamPlayback=dict(sceneId=SCENE, checkpoint=state.save_story_checkpoint()))
        self.request = state.current_request_id

    def test_all_orders_restore_at_each_stop_and_reach_battle(self):
        for order in permutations(SITES):
            with self.subTest(order=order):
                data = resume(self.data)
                for site in order:
                    if data["position"] != point(site):
                        before = story.view(data)["findings"]
                        self.assertEqual(submit(data, self.request, site), {})
                        data = resume(data)
                        projected = story.view(data)
                        self.assertEqual(projected["findings"], before)
                        self.assertEqual(projected["region"]["position"], dict(mapId=MAP, **point(site)))
                        with self.assertRaises(RuleError):
                            submit(data, self.request, site)
                        data["position"] = point(site)
                    self.assertIn("finding", submit(data, self.request, site))
                    data = resume(data)
                    with self.assertRaises(RuleError):
                        submit(data, self.request, site)
                self.assertEqual(list(story.view(data)["findings"]), list(SITES))
                submit(data, self.request, FINISH)
                self.assertNotIn("inspectionVisit", data["garamPlayback"])
                for _ in range(3):
                    frame = story.view(data)
                    submit(data, frame["requestId"], frame["action"])
                self.assertEqual(story.view(resume(data))["stepId"], "fight")

    def test_previous_partial_save_keeps_remote_result(self):
        data = self.data
        data["garamPlayback"]["findings"] = {"stone": "기존 돌 조사"}
        with self.assertRaises(RuleError):
            submit(data, self.request, FINISH)
        submit(data, self.request, "depth")
        submit(data, self.request, "water")
        data["position"] = point("water")
        submit(data, self.request, "water")
        frame = story.view(resume(data))
        self.assertEqual(frame["findings"]["stone"], "기존 돌 조사")
        self.assertEqual(frame["action"], FINISH)

    def test_previous_completed_inspection_can_continue_from_original_tile(self):
        data = self.data
        data["garamPlayback"]["findings"] = {target: target for target in SITES}
        self.assertEqual(story.view(data)["action"], FINISH)
        submit(data, self.request, FINISH)
        self.assertEqual(story.view(data)["stepId"], "s03")
