"""DB 변경 없이 공개 대본의 실제 게임 응답을 확인한다."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from app.postgres_game_combat import public_battle, record_action
from app.postgres_game_spectating import public_view
from app.postgres_game_story import begin_battle, release
from app.postgres_game_story import advance, finish_story_battle, view


class StoryProjectionTests(TestCase):
    def test_rest_rate_at_safe_boundary(self):
        from app.postgres_game_guild import rested
        field = dict(spawn=dict(startPoint=dict(column=0, row=0), safeRadius=2))
        for x, gain in [(2, 6), (3, 3)]:
            data = dict(attributes=dict(body=3), hp=1, fieldRestSettledAt=0,
                        position=dict(column=x, row=0), lastMapId="test")
            result = rested(data, dict(data=data, seen=60), 60, {"test": field})
            self.assertEqual(result["hp"], 1 + gain)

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
                self.assertNotIn("playerPower", step)
                hero = dict(data, attributes=dict(body=3, spirit=1), hp=1)
                self.assertEqual(view(hero)["playerPower"], 71)
                self.assertEqual(view(dict(hero, hp=20))["playerPower"], 71)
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

    def test_map_scoped_directions(self):
        from app.postgres_game_story import project_stage

        doc, graphs = release()
        covered = set()
        for scene, graph in graphs.items():
            bindings = doc["scenes"][scene].get("bindings", {})
            stages = bindings.get("stages", {})
            if not stages:
                continue
            for key, command in graph.steps.items():
                if command["op"] not in ("appear","disappear","moveVisual","motion","camera","face"):
                    continue
                for map_id in stages:
                    before = project_stage(graph, Mock(step_id=key, sequence=7), bindings, map_id)
                    after = project_stage(graph, Mock(step_id=command["next"], sequence=8), bindings, map_id)
                    if not before.get("pendingDirection"):
                        self.assertNotEqual(after.get("sourceStepId"), key)
                        continue
                    self.assertNotIn("paths", before)
                    self.assertEqual(after["sourceStepId"], key)
                    self.assertEqual(after["slot"], 8)
                    direction, = after["directions"]
                    self.assertNotIn("next", direction)
                    self.assertEqual(direction["op"], command["op"])
                    actor = command.get("actor")
                    if command["op"] == "moveVisual":
                        route = after["movement"]
                        self.assertEqual(route["origin"], before["anchors"][before["cast"][actor]["anchor"]])
                        self.assertEqual(route["cells"][-1], after["anchors"][after["cast"][actor]["anchor"]])
                    if command["op"] == "appear":
                        self.assertNotIn(actor, before["cast"])
                        self.assertIn(actor, after["cast"])
                    if command["op"] == "disappear":
                        self.assertIn(actor, before["cast"])
                        self.assertNotIn(actor, after["cast"])
                    covered.add((scene, key))
                self.assertIn((scene, key), covered)
            self.assertIsNone(project_stage(graph, Mock(step_id=key), bindings, "unrelated"))
        self.assertEqual(len({scene for scene, _ in covered}), 10)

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
