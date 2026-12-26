"""공개 종료 저장본으로 후속 편성·현장 도착을 건너뛸 수 없는지 검사한다."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_story as story
from app.rule_errors import RuleError
from app.story_confirmations import journal_scenes
from app.story_continuation import RELEASED_GRAPH

SCENE = "CS-GARAM-SC0033"
FOLLOWING = "CS-GARAM-SC0034"
PREPARATION = SCENE + "/step-07"
TOWN = dict(mapId="stonewarm", column=12, row=15)
SITE = dict(mapId="broken-quarry", column=20, row=24)


def completed_player(choice):
    # 확장 전 7슬롯 실행본으로 두 준비 경로를 끝까지 진행한 저장 형태다.
    checkpoint = dict(execution_id=SCENE, graph_hash=RELEASED_GRAPH, step_id="end", sequence=11,
                      finished_children=[], completed=True, paused=False)
    saved = dict(sceneId=SCENE, checkpoint=checkpoint, completedScenes=[SCENE],
                 choices={PREPARATION: choice}, findings={},
                 confirmedRecords={SCENE: ["step-03-1", "step-03-2", "step-03-3"]})
    return dict(achievementSeasonId="initial", garamPlayback=saved, position=dict(column=12, row=15))


class ContinuationTests(TestCase):
    def test_resume_before_completion(self):
        for choice in ("PREPARE_ROUTE", "PREPARE_IN_TOWN"):
            for step, sequence, expected in (("step-07", 8, "step-07"),
                                             (f"step-07-{choice}-1", 9, f"step-07-{choice}-1"),
                                             ("end", 10, "step-08")):
                data = completed_player(choice)
                saved = data["garamPlayback"]
                saved["completedScenes"].clear()
                saved.pop("confirmedRecords")
                if sequence == 8:
                    saved.pop("choices")
                saved["checkpoint"].update(completed=False, step_id=step, sequence=sequence)
                before = deepcopy(data)
                self.assertEqual(story.view(data)["stepId"], expected)
                self.assertEqual(len(journal_scenes(data, story.release())[0]["records"]), 3)
                self.assertEqual(data, before)
                saved["checkpoint"]["sequence"] += 1
                self.assertEqual(story.view(data)["status"], "CHECKPOINT_MISMATCH")

    def test_resume_on_accepted_action_only(self):
        snapshot = story.release()
        for choice in ("PREPARE_ROUTE", "PREPARE_IN_TOWN"):
            data = completed_player(choice)
            if choice == "PREPARE_ROUTE":
                data["garamPlayback"].pop("confirmedRecords")
            before = deepcopy(data)
            records = journal_scenes(data, story.release())
            with patch.object(story, "release", return_value=snapshot):
                first = story.view(data)
                self.assertEqual(first["action"], "CONFIRM_FORMATION")
                self.assertEqual(first["region"]["position"], TOWN)
                self.assertEqual(first, story.view(data))
                command = SimpleNamespace(action=first["action"], stepRequestId=first["requestId"])
                player = dict(data=data)
                with self.assertRaises(RuleError):
                    story.act(None, player, dict(name=SITE["mapId"]), command, 0)
                self.assertEqual(data, before)
                story.act(None, player, dict(name=TOWN["mapId"]), command, 0)
                with self.assertRaises(RuleError):
                    story.act(None, player, dict(name=TOWN["mapId"]), command, 0)
                data = json.loads(json.dumps(data))
                arrival = story.view(data)
                self.assertEqual(arrival["region"]["position"], SITE)
                command = SimpleNamespace(action=arrival["action"], stepRequestId=arrival["requestId"])
                with self.assertRaises(RuleError):
                    story.act(None, dict(data=data), dict(name=TOWN["mapId"]), command, 0)
                data["position"] = dict(column=20, row=24)
                story.act(None, dict(data=data), dict(name=SITE["mapId"]), command, 0)
                story.advance(data, "approved")
                saved = data["garamPlayback"]
                self.assertEqual(saved["sceneId"], FOLLOWING)
                self.assertEqual(saved["choices"][PREPARATION], choice)
                self.assertEqual(saved["completedScenes"].count(SCENE), 1)
                self.assertEqual(journal_scenes(data, snapshot), records)

    def test_reject_unrecognized_completion(self):
        data = completed_player("PREPARE_ROUTE")
        snapshot = story.release()
        with patch.object(story, "release", return_value=snapshot):
            for change in (dict(graph_hash="unknown"), dict(completed=False), dict(paused=True),
                           dict(sequence=0), dict(step_id="step-07"), dict(execution_id="other")):
                invalid = deepcopy(data)
                invalid["garamPlayback"]["checkpoint"].update(change)
                self.assertEqual(story.view(invalid)["status"], "CHECKPOINT_MISMATCH")
            for change in (dict(completedScenes=[]), dict(choices={}), dict(completedScenes=[SCENE, FOLLOWING])):
                invalid = deepcopy(data)
                invalid["garamPlayback"].update(change)
                self.assertEqual(story.view(invalid)["status"], "CHECKPOINT_MISMATCH")

    def test_missing_destination_keeps_save_untouched(self):
        data = completed_player("PREPARE_IN_TOWN")
        before = deepcopy(data)
        snapshot = story.release()
        snapshot = deepcopy(snapshot[0]), snapshot[1]
        del snapshot[0]["scenes"][SCENE]["bindings"]["regions"]["step-09"]
        with patch.object(story, "release", return_value=snapshot):
            self.assertEqual(story.view(data)["status"], "CHECKPOINT_MISMATCH")
            self.assertEqual(data, before)
