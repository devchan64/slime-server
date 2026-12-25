"""DB 변경 없이 공개 대본의 실제 게임 응답을 확인한다."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from app.postgres_game_combat import public_battle, record_action
from app.postgres_game_spectating import public_view
from app.postgres_game_story import begin_battle, release
from app.postgres_game_story import advance, finish_story_battle, view


class StoryProjectionTests(TestCase):
    def test_garam_objectives_and_encounters(self):
        data = {"achievementSeasonId": "initial"}
        completed, battles = [], []
        for _ in range(1000):
            step = view(data)
            if step["status"] == "COMPLETED":
                break
            event = {"WAIT_INPUT": "continue", "WAIT_ANIMATION": "shown",
                     "WAIT_BATTLE": "battle", "WAIT_CHOICE": "choice"}.get(step["status"], "approved")
            value = None
            if event == "battle":
                self.assertGreater(step["recommendedPower"], 0)
                self.assertTrue(step["objective"])
                battles.append(step["sceneId"])
                battle = dict(id="sample", storySceneId=step["sceneId"], storyRequest=step["requestId"])
                battle.update(turnId=3, units=[dict(id="hero", side="ally", hp=7),
                                               dict(id="enemy", side="enemy", hp=0)])
                record_action(battle, 0, "ATTACK", 1, damage=5)
                finish_story_battle(data, battle, "WIN", 100)
                final = data["lastResult"]["finalAction"]
                self.assertEqual(final["targetId"], "enemy")
                self.assertTrue(final["presentationHits"][0]["targetHealthDepleted"])
                self.assertEqual(data["lastResult"]["storySceneId"], step["sceneId"])
                self.assertEqual(data["lastResult"]["result"], "WIN")
                continue
            if event == "choice":
                value = step["options"][0]["id"]
            if step["op"] == "complete":
                self.assertNotIn("nextScene", step)
                self.assertEqual(step["releaseEnd"], step["sceneId"] == "CS-GARAM-SC0033")
                if step["sceneId"] == "CS-GARAM-SC0002":
                    self.assertIn("합류", step["objective"])
                completed.append(step["sceneId"])
            advance(data, event, value)
        self.assertEqual(step["status"], "COMPLETED")
        self.assertEqual(len(completed), 34)
        self.assertEqual(len(battles), 10)

    def test_all_encounter_appearances(self):
        document, graphs = release()
        scenes, humans = set(), set()
        board = dict(id="sample", columns=5, rows=4, elevations=[[0]*5 for _ in range(4)],
                     blocked=[], allySpawns=[dict(column=0,row=1)],
                     enemySpawns=[dict(column=4,row=i) for i in range(4)])
        for scene, graph in graphs.items():
            for step in graph.steps.values():
                if step["op"] != "battle":
                    continue
                scenes.add(scene)
                encounter = document["scenes"][scene]["bindings"]["encounters"][step["encounter"]]
                db = Mock()
                player = dict(id="hero", channel="sample", data=dict(hp=10, attributes=dict(body=10)))
                with patch("app.postgres_game_story.arena", return_value=board), patch("app.postgres_game_story.deploy"):
                    begin_battle(db, player, dict(name="sample", arenas=["sample"]), scene,
                                 Mock(current_request_id="request"), encounter, 1, {})
                battle = db.execute.call_args.args[1][-1].obj
                legacy = deepcopy(battle)
                for unit in legacy["units"][1:]:
                    if unit.get("storyOpponent"):
                        self.assertEqual((unit["appearance"], unit["sizeClass"]), ("human", "medium"))
                        unit["appearance"] = unit.pop("monsterTypeId")
                        unit.pop("sizeClass")
                for saved in (battle, legacy):
                    before = deepcopy(saved)
                    for state in (public_battle(saved, "hero"), public_view(saved, "hero", {})):
                        for index, unit in enumerate(state["units"][1:]):
                            if not encounter.get("opponents"):
                                self.assertEqual(unit["appearance"], "slime")
                                continue
                            sheet = encounter["opponents"][index]["battleActor"]
                            humans.add(sheet)
                            self.assertEqual((unit["appearance"], unit["sizeClass"], unit["monsterTypeId"]),
                                             ("human", "medium", sheet))
                    self.assertEqual(saved, before)
        self.assertEqual(len(scenes), 10)
        self.assertEqual(humans, {"guard", "pursuer", "captain"})
