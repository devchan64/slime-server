from itertools import product
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from app import trace_story as story
from app.domain import story_regions
from app.rule_errors import RuleError


class TraceEvents(TestCase):
    def test_water_gate_only_closes_for_current_character(self):
        data = dict(characterStoryId="trace", traceProgress=dict(scene="52.01"))
        node = dict(id="reed-knee", connections=[dict(target=k) for k in ("waterknot", "rope-bank", "white-ledge")])
        node["guardCenters"] = [dict(cityId="waterknot", connectionId="south")]
        visible = story_regions.visible_map(data, node)
        self.assertEqual(visible["guardCenters"], [])
        self.assertEqual(len(node["guardCenters"]), 1)
        self.assertEqual([g["target"] for g in visible["connections"]], ["rope-bank", "white-ledge"])
        self.assertTrue(story_regions.closed_water_gate(data, "waterknot", "reed-knee"))
        data["traceProgress"]["scene"] = "53.01"
        self.assertEqual(story_regions.visible_map(data, node), node)

    @skipUnless(story.enabled(), "비공개 트레이스 실행본 필요")
    def test_guard_bypass_requires_arrival_and_never_awards_victory(self):
        data = dict(characterStoryId="trace", traceProgress=dict(scene="20.05"), lastMapId="waterknot")
        step = story.view(data)
        body = SimpleNamespace(stepRequestId=step["requestId"], action="trace:bypassBattle")
        field = dict(name="moonstone-flat")
        with self.assertRaises(RuleError):
            story.act(data, body, 0, field=field)
        data.update(lastMapId=field["name"], position=dict(column=15,row=15))
        step = story.view(data)
        self.assertEqual(step["options"][0]["id"], body.action)
        self.assertEqual(step["action"], "traceEvent:battle")
        story.act(data, body, 0, field=field)
        self.assertEqual(story.view(data)["sceneId"], "20.06")
        self.assertNotIn("victory", data["traceProgress"])
        with self.assertRaises(RuleError):
            story.act(data, body, 0, field=field)
        data["traceProgress"]["scene"] = "04.07"
        data.update(lastMapId="white-ledge", position=dict(column=18,row=15))
        body.stepRequestId = story.view(data)["requestId"]
        with self.assertRaises(RuleError):
            story.act(data, body, 0, field=dict(name="white-ledge"))

    @skipUnless(story.enabled(), "비공개 트레이스 실행본 필요")
    def test_all_routes(self):
        scenes = story.release()
        options = [list(s["options"]) for s in scenes.values() if "options" in s]
        covered, endings = set(), set()
        for route in product(*options):
            data = dict(characterStoryId="trace", skills={}, traceProgress={})
            for _ in range(len(scenes)):
                step = story.view(data)
                key = step["sceneId"]
                if step["status"] == "COMPLETED":
                    endings.add(key)
                    break
                covered.add(key)
                event = scenes[key]["fieldEvent"]
                field = dict(name=event["mapId"])
                data.update(lastMapId=field["name"], position=event.get("position", {}))
                body = SimpleNamespace(stepRequestId=step["requestId"], action="CONTINUE")
                if event.get("kind"):
                    with self.assertRaises(RuleError):
                        story.act(data, body, 0, field=field)
                if event.get("kind") == "battle":
                    battle = dict(id=key, storySceneId=key, storyRequest=body.stepRequestId)
                    data.update(battleId=key)
                    story.finish_encounter(data, battle, "WIN")
                    step = story.view(data)
                    body.stepRequestId = step["requestId"]
                if "check" in scenes[key]:
                    correct = scenes[key]["check"]["correct"]
                    if key == "55.11":
                        correct = int("07.01" in route) + int("35.01" in route)
                    body.action = story.answer_id((correct + 1) % len(step["options"]))
                    with self.assertRaises(RuleError):
                        story.act(data, body, 0, field=field)
                    self.assertEqual(story.view(data)["sceneId"], key)
                    body.action = story.answer_id(correct)
                else:
                    body.action = step["action"] or next(o["id"] for o in step["options"] if o["id"][6:] in route)
                with patch.object(story, "grant_card"):
                    story.act(data, body, 0, field=field, db=Mock(), player=dict(id="p"))
            else:
                self.fail("경로 순환")
            self.assertEqual(data["traceProgress"]["trapState"], "release")
            record = story.view(data)["traceJourney"]
            self.assertTrue(record["endingReached"])
            self.assertEqual((record["completed"], record["total"]), (600, 600))
            self.assertEqual(story.achievement_progress(data)["percent"], 100)
            self.assertEqual(record["captures"], 3 + ("07.01" in route) + ("35.01" in route) + ("44.01" in route))
            self.assertEqual(len(record["choices"]), 4)
            self.assertNotIn("requestId", story.view(data))
        self.assertEqual(covered, set(scenes))
        self.assertEqual(endings, story.ENDPOINTS)

    @skipUnless(story.enabled(), "비공개 트레이스 실행본 필요")
    def test_replay_preserves_assets_and_requires_completed_run_in_town(self):
        finished = dict(scene=None, ending=story.route(())[-1], choices=[], samples={"a": "b"}, finishedAt=7)
        assets = dict(hp=4, fp=321, skills={"skill": 1}, skillCards={}, equipment=["trap"])
        data = dict(characterStoryId="trace", traceProgress=finished, lastMapId="upper-valley", **assets)
        self.assertTrue(story.view(data)["traceReplayTravel"])
        town = dict(name="waterknot")
        data["lastMapId"] = town["name"]
        offer = story.view(data)
        body = SimpleNamespace(action=offer["traceReplayAction"], stepRequestId=offer["requestId"])
        for extra in ({story.REVIEW: {}}, {"lastMapId": "upper-valley"}, {"traceProgress": {}}):
            with self.assertRaises(RuleError):
                story.act(data | extra, body, 8, field=town)
        with self.assertRaises(RuleError):
            story.act(data, body, 8, field=dict(name="upper-valley"))
        story.act(data, body, 8, field=town)
        self.assertEqual(data["traceProgress"], {"scene": "01.01"})
        self.assertEqual(data["traceCompletedRuns"], [finished])
        self.assertEqual(story.view(data)["traceJourney"]["completed"], 0)
        self.assertEqual(story.achievement_progress(data)["percent"], 100)
        for scene in story.CARD_REWARDS:
            story.grant_card(data, scene, 9)
        self.assertEqual(data["skillCards"], {})
        self.assertEqual({key: data[key] for key in assets}, assets)
        with self.assertRaises(RuleError):
            story.act(data, body, 9, field=town)
        data["traceProgress"] = finished.copy()
        with self.assertRaises(RuleError):
            story.act(data, body, 10, field=town)


class TraceReadingTests(TestCase):
    def test_choice_narration_is_private_to_this_run(self):
        common = dict(actor="안내인", text="어서 와요.")
        scene = dict(lines=[common, dict(requiresChoice="07.01", text="왼쪽 길"),
                           dict(requiresChoice="08.01", text="오른쪽 길")])
        for target, expected in (("07.01", "왼쪽 길"), ("08.01", "오른쪽 길")):
            self.assertEqual(story.reading_lines(scene, dict(choices=[target])), [common, dict(text=expected)])
        self.assertEqual(story.reading_lines(scene, {}), [common])
