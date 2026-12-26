"""공개 장면으로 조사 중 재접속과 이전 저장본의 비교 화면을 검증한다."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from app.postgres_game_story import act, release, view
from app.rule_errors import RuleError
from app.story_engine import start_story_playback

SCENE = "CS-GARAM-SC0008"
FINISH = "FINISH_INSPECTION"
EVIDENCE = SCENE + "/step-01"


def inspection_player():
    doc, graphs = release()
    checkpoint = start_story_playback(graphs[SCENE], SCENE).save_story_checkpoint()
    pos = doc["scenes"][SCENE]["bindings"]["positions"]["step-01"]
    return dict(achievementSeasonId="initial", lastMapId=pos["mapId"],
                position=dict(column=pos["column"], row=pos["row"]),
                garamPlayback=dict(sceneId=SCENE, checkpoint=checkpoint))


def submit(data, request, action):
    body = SimpleNamespace(action=action, stepRequestId=request)
    return act(None, dict(data=data), dict(name=data["lastMapId"]), body, 0)


class InspectionTests(TestCase):
    def test_compare_before_advancing(self):
        for first, second in (("CHECK_ROPE", "CHECK_TRACKS"), ("CHECK_TRACKS", "CHECK_ROPE")):
            data = inspection_player()
            request = view(data)["requestId"]
            self.assertNotIn("action", view(data))
            one = submit(data, request, first)["finding"]
            data = json.loads(json.dumps(data))
            self.assertEqual(view(data)["findings"], {first: one})
            for invalid in (first, FINISH, "UNKNOWN"):
                before = deepcopy(data)
                with self.assertRaises(RuleError):
                    submit(data, request, invalid)
                self.assertEqual(data, before)
            two = submit(data, request, second)["finding"]
            data = json.loads(json.dumps(data))
            ready = view(data)
            self.assertEqual(ready["requestId"], request)
            self.assertEqual(ready["action"], FINISH)
            self.assertEqual(ready["finishLabel"], "두 흔적의 방향을 확인한다")
            self.assertEqual(list(ready["findings"]), ["CHECK_ROPE", "CHECK_TRACKS"])
            self.assertEqual(ready["findings"], {first: one, second: two})
            with self.assertRaises(RuleError):
                submit(data, request, second)
            submit(data, request, FINISH)
            data = json.loads(json.dumps(data))
            self.assertEqual(view(data)["stepId"], "step-02")
            self.assertEqual(view(data)["findings"], ready["findings"])
            self.assertEqual(data["garamPlayback"]["evidence"][EVIDENCE], ready["findings"])
            before = deepcopy(data)
            with self.assertRaises(RuleError):
                submit(data, request, FINISH)
            self.assertEqual(data, before)

    def test_previous_auto_completed_inspection(self):
        data = inspection_player()
        saved = data["garamPlayback"]
        saved["checkpoint"].update(step_id="step-02", sequence=1)
        saved["evidence"] = {EVIDENCE: {"CHECK_TRACKS": "수레", "CHECK_ROPE": "끈"},
                             "other/step-01": {"CHECK_ROPE": "다른 장면"}}
        before = deepcopy(data)
        result = view(data)
        self.assertEqual(result["findings"], {"CHECK_ROPE": "끈", "CHECK_TRACKS": "수레"})
        self.assertNotEqual(result["action"], FINISH)
        self.assertEqual(data, before)
        del saved["evidence"]
        self.assertFalse(view(data).get("findings"))


class RecordComparisonTest(TestCase):
    def test_preview_uses_only_current_rows_in_confirmation_order(self):
        from app.postgres_game_story import comparison_records

        bindings = {"records": {"a": ["A", "first"], "b": ["B", "second"], "future": ["C", "hidden"]}}
        step = {"action": "VERIFY_WITNESS", "onConfirmRecords": ["b", "a"]}
        self.assertEqual(comparison_records(step, bindings), [
            {"title": "B", "text": "second"}, {"title": "A", "text": "first"},
        ])
        self.assertEqual(comparison_records(dict(step, recordVisibility="confirmed"), bindings), [])
        self.assertEqual(comparison_records(dict(step, action="OTHER"), bindings), [])
