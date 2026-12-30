import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from app.map_asset_source import read_verified_map_source_document
from app.story_engine import (StoryPlaybackState, advance_story_playback, project_story_step,
                              start_story_playback)
from app.story_playback import scene_facts
from app.story_release import load_release, read_image


class StoryReleaseTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc, cls.graphs = load_release()

    def test_regular_story_includes_every_scene_through_epilogue(self):
        # 실행본에 장면이 남아 있어도 중간 종료나 순서 변경은 허용하지 않는다.
        expected = ["opening", *(f"CS-GARAM-SC{number:04d}" for number in range(1, 414))]
        self.assertEqual(list(self.graphs), expected)
        self.assertEqual(self.doc["releaseEnd"], {"sceneId": expected[-1], "beatIndex": 17})
        for scene, successor in zip(expected, [*expected[1:], None]):
            exits = {step["nextScene"] for step in self.graphs[scene].steps.values()
                     if step["op"] == "complete"}
            self.assertEqual(exits, {successor}, scene)

    def test_tessa_record_review_requires_return_to_iseulon(self):
        # 적재장 조사를 끝낸 숲에서는 도시 복귀 지문과 기록 확인이 열리지 않아야 한다.
        bindings = self.doc["scenes"]["CS-GARAM-SC0117"]["bindings"]
        room = dict(mapId="iseulon", column=16, row=24)
        self.assertEqual(bindings["regions"]["entry"]["position"], room)
        for action in ("scope", "prepare"):
            self.assertEqual(bindings["positions"][action], room)

    def test_jaeul_archive_and_outdoor_approach(self):
        for number in range(275, 279):
            bindings = self.doc["scenes"][f"CS-GARAM-SC{number:04d}"]["bindings"]
            positions = bindings["positions"]
            entry = bindings["regions"]["entry"]["position"]
            expected = "jaeul" if number < 278 else "jaeul-road"
            self.assertEqual(entry["mapId"], expected)
            self.assertIn(entry, positions.values())
            self.assertEqual({p["mapId"] for p in positions.values()}, {expected})
        self.assertNotEqual(positions["clear"], positions["rest"])
        self.assertEqual(positions["walk"], positions["clear"])

    def test_slope_handoff_requires_return_to_cargo_after_victory(self):
        scene = "CS-GARAM-SC0240"
        bindings = self.doc["scenes"][scene]["bindings"]
        guard = bindings["encounters"]["guard"]
        positions = bindings["positions"]
        cargo = dict(mapId="crystal-cut", column=15, row=15)
        for role in ("support", "release", "finish"):
            self.assertEqual(positions[role], cargo)
        self.assertEqual(guard["returnPosition"], dict(column=15, row=16))
        self.assertEqual(guard["encounterPosition"], guard["returnPosition"])
        steps = self.graphs[scene].steps
        self.assertEqual(steps["guard"]["victory"], "finish")
        self.assertEqual(steps["finish"]["at"], "finish")
        for result in ("defeat", "escape"):
            self.assertEqual(steps["guard"][result], "guard")

    def test_orsen_objectives_stay_on_the_upper_path(self):
        # 남쪽 (14,18)은 절벽 아래라 호위조에서 두 칸으로 보여도 56칸을 우회한다.
        bindings = self.doc["scenes"]["CS-GARAM-SC0399"]["bindings"]
        positions = bindings["positions"]
        encounters = bindings["encounters"]
        for name, row in (("guard", 16), ("battle", 12)):
            encounter = encounters[name]
            self.assertEqual(encounter["mapId"], "dawn-overlook")
            self.assertEqual(encounter["encounterPosition"], dict(column=14, row=row))
            self.assertEqual(encounter["returnPosition"], encounter["encounterPosition"])
        for name, row in (("turn", 14), ("link", 14), ("check", 12)):
            self.assertEqual(positions[name], dict(mapId="dawn-overlook", column=14, row=row))

    def test_replay_to_release_end(self):
        for option in (0, -1):
            choices = {}
            for scene, graph in self.graphs.items():
                bindings = self.doc["scenes"][scene].get("bindings", {})
                facts = scene_facts({"choices": choices}, bindings)
                state = start_story_playback(graph, scene, facts={"openingPending": True, **facts})
                for _ in range(200):
                    checkpoint = json.loads(json.dumps(state.save_story_checkpoint()))
                    state = StoryPlaybackState.restore_story_checkpoint(graph, checkpoint)
                    if state.completed:
                        break
                    view = project_story_step(graph, state)
                    self.assertNotIn("next", view)
                    step = graph.steps[state.step_id]
                    event = {"WAIT_INPUT": "continue", "WAIT_ANIMATION": "shown",
                             "WAIT_BATTLE": "battle"}.get(view["status"], "approved")
                    value = None
                    if step["op"] == "choice":
                        event, value = "choice", step["options"][option]["id"]
                        choices[f"{scene}/{step['id']}"] = value
                    if event == "battle":
                        value = "victory"
                    state = advance_story_playback(graph, state, request_id=state.current_request_id,
                                                   event=event, value=value, facts=facts)
                self.assertTrue(state.completed, scene)
        self.assertEqual(len(self.graphs), 414)
        departure = self.graphs["CS-GARAM-SC0033"]
        self.assertEqual(self.graphs["CS-GARAM-SC0069"].steps["end"]["nextScene"], "CS-GARAM-SC0070")
        final = self.graphs["CS-GARAM-SC0413"]
        self.assertEqual(departure.steps["step-08"]["action"], "CONFIRM_FORMATION")
        self.assertEqual(departure.steps["step-09"]["op"], "arrive")
        self.assertIsNone(final.steps["end"]["nextScene"])

    def test_checkpoint_and_duplicate_event(self):
        graph = self.graphs["opening"]
        initial = start_story_playback(graph, "demo", facts={"openingPending": True})
        later = advance_story_playback(graph, initial, request_id=initial.current_request_id, event="shown")
        self.assertEqual(advance_story_playback(graph, later, request_id=initial.current_request_id,
                                                event="shown"), later)
        with self.assertRaises(ValueError):
            StoryPlaybackState.restore_story_checkpoint(self.graphs["CS-GARAM-SC0001"],
                                                        later.save_story_checkpoint())

    def test_asset_mismatch(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            key, entry = next(iter(self.doc["assets"].items()))
            image = root / entry["path"]
            image.parent.mkdir(parents=True)
            image.write_bytes(b"mismatch")
            with self.assertRaisesRegex(ValueError, "해시"):
                read_image(self.doc, key, root)
            path = root / "map_names/meadow.yaml"
            path.parent.mkdir()
            path.write_text("data: {}")
            with self.assertRaisesRegex(ValueError, "해시"):
                read_verified_map_source_document("map_names/meadow.yaml", root)
            with self.assertRaises(ValueError):
                read_verified_map_source_document("../meadow.yaml", root)

    def test_unreleased_link(self):
        with TemporaryDirectory() as folder:
            doc = json.loads(json.dumps(self.doc))
            doc["scenes"]["CS-GARAM-SC0033"]["script"]["steps"][-1]["nextScene"] = "hidden"
            path = Path(folder) / "invalid.json"
            path.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                load_release(path)
