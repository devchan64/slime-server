"""공개 종료 저장본으로 후속 편성·현장 도착을 건너뛸 수 없는지 검사한다."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import postgres_game_story as story
from app.rule_errors import RuleError
from app.story_confirmations import journal_scenes
from app.story_engine import compile_story_scene, start_story_playback

SCENE = "CS-GARAM-SC0033"
FOLLOWING = "CS-GARAM-SC0034"
PREPARATION = SCENE + "/step-07"
TOWN = dict(mapId="stonewarm", column=12, row=15)
SITE = dict(mapId="broken-quarry", column=20, row=24)


def extended_snapshot():
    # 공개 대본에 최소 연결 단계만 추가한다. 비공개 후속 원장이 없어도 실행한다.
    doc, graphs = story.release()
    doc, graphs = deepcopy(doc), dict(graphs)
    source = doc["scenes"][SCENE]
    steps = source["script"]["steps"]
    for step in steps:
        if step.get("next") == "end":
            step["next"] = "step-08"
    steps[-1:] = [
        dict(id="step-08", op="interact", action="CONFIRM_FORMATION", at="step-08",
             label="편성", objective="편성 확인", next="step-09"),
        dict(id="step-09", op="arrive", region="step-09", objective="도착", next="end"),
        dict(id="end", op="complete", nextScene=FOLLOWING),
    ]
    bindings = source["bindings"]
    bindings["positions"]["step-08"] = TOWN
    bindings["regions"]["step-09"] = dict(position=SITE)
    bindings["confirmations"]["step-08"] = dict(party=["raon", "mire"])
    graphs[SCENE] = compile_story_scene(source["script"])
    script = dict(source["script"], sceneId=FOLLOWING, entry="end",
                  steps=[dict(id="end", op="complete", nextScene=None)])
    doc["scenes"][FOLLOWING] = dict(script=script)
    graphs[FOLLOWING] = compile_story_scene(script)
    doc["releaseEnd"] = dict(sceneId=FOLLOWING, beatIndex=0)
    return doc, graphs


def completed_player(choice):
    graph = story.release()[1][SCENE]
    saved = dict(sceneId=SCENE, checkpoint=start_story_playback(graph, SCENE).save_story_checkpoint())
    data = dict(achievementSeasonId="initial", garamPlayback=saved, position=dict(column=12, row=15))
    for _ in range(15):
        view = story.view(data)
        if view["status"] == "COMPLETED":
            return json.loads(json.dumps(data))
        event = {"WAIT_INPUT": "continue", "WAIT_CHOICE": "choice",
                 "WAIT_ANIMATION": "shown"}.get(view["status"], "approved")
        story.advance(data, event, choice if event == "choice" else None)
    raise AssertionError("이전 종료점에 도달하지 못했습니다.")


class ContinuationTests(TestCase):
    def test_resume_on_accepted_action_only(self):
        snapshot = extended_snapshot()
        for choice in ("PREPARE_ROUTE", "PREPARE_IN_TOWN"):
            data = completed_player(choice)
            if choice == "PREPARE_ROUTE":
                data["garamPlayback"].pop("confirmedRecords")
            before = deepcopy(data)
            records = journal_scenes(data, story.release())
            self.assertEqual(story.view(data)["status"], "COMPLETED")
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
        snapshot = extended_snapshot()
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
        snapshot = extended_snapshot()
        del snapshot[0]["scenes"][SCENE]["bindings"]["regions"]["step-09"]
        with patch.object(story, "release", return_value=snapshot):
            self.assertEqual(story.view(data)["status"], "CHECKPOINT_MISMATCH")
            self.assertEqual(data, before)
