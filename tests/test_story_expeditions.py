"""구판의 두 결말, 현장 재개, 선택 합류와 최종 전투의 독립 연결을 검증한다."""
from copy import deepcopy
import json
from unittest import TestCase

from app import story_duel
from app.postgres_game_maps import EXPEDITION_MAPS, unlocked_destination
from app.postgres_game_story import advance, release, view
from app.story_continuation import SECOND_DIGEST, SECOND_END, THIRD_START
from app.story_engine import compile_story_scene, start_story_playback, advance_story_playback
from app.story_playback import scene_facts

PREPARATION = "CS-GARAM-SC0154"
LAST_LINKS = "CS-GARAM-SC0404"


def at_scene(scene, graph):
    state = start_story_playback(graph, scene)
    return dict(achievementSeasonId="initial",
                garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint(), choices={}))


class ExpeditionTests(TestCase):
    def test_old_ending_reopens_only_after_accepted_input(self):
        script = deepcopy(release()[0]["scenes"][SECOND_END]["script"])
        # 구판 종료 저장(e98d6cc)은 개명 전 발화까지 포함해 해시를 계산했다.
        for step in script["steps"]:
            if step["op"] == "say":
                step["actor"] = step["actor"].replace("리네", "하린")
                step["text"] = step["text"].replace("리네가", "하린이").replace("리네는", "하린은").replace("달래 씨", "정임 씨")
        script["steps"][-1]["nextScene"] = None
        graph = compile_story_scene(script)
        self.assertEqual(graph.digest, SECOND_DIGEST)
        for choice in ("now", "later"):
            data = at_scene(SECOND_END, graph)
            saved = data["garamPlayback"]
            state = start_story_playback(graph, SECOND_END)
            while not state.completed:
                before = deepcopy(data)
                self.assertEqual(view(data)["stepId"], state.step_id)
                self.assertEqual(before, data)
                step = graph.steps[state.step_id]
                event = {"say": "continue", "choice": "choice"}.get(step["op"], "approved")
                if event == "choice":
                    saved["choices"][f"{SECOND_END}/next"] = choice
                state = advance_story_playback(graph, state, request_id=state.current_request_id,
                                               event=event, value=choice if event == "choice" else None)
                saved["checkpoint"] = state.save_story_checkpoint()
            saved["completedScenes"] = [SECOND_END]
            before = deepcopy(data)
            self.assertEqual(view(data)["sceneId"], THIRD_START)
            self.assertEqual(data, before)
            damaged = deepcopy(data)
            damaged["garamPlayback"]["checkpoint"]["sequence"] += 1
            self.assertEqual(view(damaged)["status"], "CHECKPOINT_MISMATCH")
            advance(data, "continue")
            self.assertEqual(saved["sceneId"], THIRD_START)
            self.assertEqual(saved["choices"], before["garamPlayback"]["choices"])

    def test_salt_flat_extensions_follow_the_same_expedition_gate(self):
        for destination in ("whiteridge-pass", "whiteridge", "windknot-road", "windknot"):
            with self.subTest(destination=destination):
                self.assertIn(destination, EXPEDITION_MAPS)
                self.assertFalse(unlocked_destination({}, destination))
                cleared = {"garamPlayback": {"completedScenes": [SECOND_END]}}
                self.assertTrue(unlocked_destination(cleared, destination))
                self.assertFalse(unlocked_destination(dict(cleared, characterStoryId="trace"), destination))

    def test_gates_require_completion(self):
        for area in EXPEDITION_MAPS:
            for history in ([], ["CS-GARAM-SC0068"], SECOND_END, None):
                self.assertFalse(unlocked_destination({"garamPlayback": {"completedScenes": history}}, area))
            self.assertTrue(unlocked_destination({"garamPlayback": {"completedScenes": [SECOND_END]}}, area))
        self.assertFalse(unlocked_destination({"garamPlayback": {"completedScenes": [SECOND_END]}}, "other"))
        self.assertTrue(unlocked_destination({}, "meadow"))

    def test_hold_restores_only_chosen_picture(self):
        pictures = []
        for answer in ("ready", "city"):
            data = at_scene(PREPARATION, release()[1][PREPARATION])
            for _ in range(30):
                step = view(data)
                if step["op"] == "choice":
                    break
                advance(data, "continue" if step["op"] == "say" else "approved")
            advance(data, "choice", answer)
            picture = view(data)["illustration"]
            pictures.append(picture["url"])
            advance(data, "continue")
            restored = json.loads(json.dumps(data))
            self.assertEqual(view(restored)["stepId"], "s23")
            self.assertEqual(view(restored)["illustration"], picture)
            advance(restored, "continue")
            self.assertNotIn("heldPicture", restored["garamPlayback"])
        self.assertNotEqual(*pictures)

    def test_earlier_choice_selects_next_investigation(self):
        scene = "CS-GARAM-SC0074"
        doc, graphs = release()
        bindings = doc["scenes"][scene]["bindings"]
        for option, target in (("high", "arc"), ("low", "track")):
            saved = dict(choices={"CS-GARAM-SC0073/route": option})
            facts = scene_facts(saved, bindings)
            state = start_story_playback(graphs[scene], scene, facts=facts)
            saved.update(sceneId=scene, checkpoint=state.save_story_checkpoint())
            data = dict(achievementSeasonId="initial", garamPlayback=saved)
            advance(data, "continue")
            self.assertEqual(view(data)["targets"][0]["id"], target)

    def test_final_links_do_not_protect_or_destroy_each_other(self):
        encounters = release()[0]["scenes"][LAST_LINKS]["bindings"]["encounters"]
        enemies = next(iter(encounters.values()))["opponents"]
        battle = dict(units=[])
        for spec in enemies:
            link = dict(hp=10, maxHp=15)
            story_duel.configure(link, spec)
            battle["units"].append(link)
        self.assertEqual(len(battle["units"]), 3)
        for link in reversed(battle["units"]):
            self.assertFalse(story_duel.protected(battle, link))
            self.assertEqual(link["hp"], 10)
            story_duel.absorb(link, 7)
            self.assertEqual(link["hp"], 13)
            story_duel.absorb(link, 12)
            self.assertEqual(link["hp"], 15)
            link.update(hp=0, dangerCells=[dict(column=1,row=1)])
            story_duel.release_ward(battle, link)
            self.assertNotIn("dangerCells", link)
