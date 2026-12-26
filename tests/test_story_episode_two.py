"""가람편의 공개된 그래프와 실제 행동 판정만 사용한다."""
from copy import deepcopy
from unittest import TestCase

from app.guard_links import hit_target
from app.postgres_game_combat import automatic_turn, in_range
from app.postgres_game_story import project_stage, release
from app.story_engine import start_story_playback, advance_story_playback
from app import story_duel

SLOPE = "CS-GARAM-SC0036"
DUEL = "CS-GARAM-SC0059"
RETURN = "CS-GARAM-SC0064"
TABLE = "CS-GARAM-SC0068"
QUARRY = "broken-quarry"
TOWN = "iseulon"


def position(column, row=0):
    return dict(column=column, row=row)


def battle_step(scene):
    document, graphs = release()
    graph = graphs[scene]
    battle = next(t for t in graph.steps.values() if t["op"] == "battle")
    return battle, document["scenes"][scene]["bindings"]["encounters"][battle["encounter"]]


class EpisodeTwoTests(TestCase):
    def test_thrower_range_and_return(self):
        step, encounter = battle_step(SLOPE)
        thrower = encounter["opponents"][0]
        self.assertEqual(thrower["attackMotion"], "ranged")
        unit = dict(range=thrower["attackRange"])
        self.assertEqual([in_range(unit, position(0), dict(position=position(x))) for x in range(1, 6)],
                         [False, True, True, True, False])
        self.assertEqual(step["victory"], "return")
        self.assertEqual(step["defeat"], "approach")
        self.assertEqual(step["escape"], "approach")
        self.assertEqual(encounter["returnPosition"], position(20, 16))
        self.assertNotEqual(release()[0]["scenes"][SLOPE]["bindings"]["positions"]["regroup"]["column"], 20)

    def test_ward_and_swing(self):
        step, encounter = battle_step(DUEL)
        ward, boss = [dict(enemy["combatStats"], position=position(x), range=[1, 1], side="enemy")
                      for x, enemy in enumerate(encounter["opponents"])]
        for unit, enemy in zip((ward, boss), encounter["opponents"], strict=True):
            story_duel.configure(unit, enemy)
        hero = dict(position=position(2), hp=20, side="ally")
        battle = dict(units=[hero, ward, boss], turnId=1)
        self.assertEqual(hit_target(battle, boss), (boss, 2))
        before = deepcopy(battle)
        self.assertEqual(automatic_turn(battle, ward, [hero]), 0)
        self.assertEqual(battle, before)
        self.assertEqual(automatic_turn(battle, boss, [hero]), 0)
        self.assertEqual(boss["dangerCells"], [position(2)])
        hero["position"] = position(1, 1)
        self.assertEqual(automatic_turn(battle, boss, [hero]), 0)
        self.assertEqual(hero["hp"], 20)
        self.assertEqual(boss["dangerCells"], [position(1, 1)])
        ward["hp"] = 0
        self.assertEqual(hit_target(battle, boss), (boss, 1))
        ward["hp"] = 10
        boss["hp"] = 0
        story_duel.release_ward(battle, boss)
        self.assertEqual(ward["hp"], 0)
        self.assertNotIn("dangerCells", boss)
        self.assertEqual(step["defeat"], step["id"])

    def test_chosen_stage_only(self):
        document, graphs = release()
        for scene, area in ((TABLE, TOWN), (RETURN, QUARRY)):
            for option in (0, 1):
                graph = graphs[scene]
                state = start_story_playback(graph, scene)
                bindings = document["scenes"][scene]["bindings"]
                choices = {}
                entrances = []
                walks = []
                while not state.completed:
                    stage = project_stage(graph, state, bindings, area, choices)
                    for direction in stage.get("directions", []):
                        if direction["op"] == "appear":
                            entrances.append(direction["actor"])
                    if "movement" in stage:
                        walks.append(stage["movement"]["origin"])
                    command = graph.steps[state.step_id]
                    event, value = "shown", None
                    if command["op"] == "choice":
                        event, value = "choice", command["options"][option]["id"]
                        choices[f"{scene}/{state.step_id}"] = value
                    elif command["op"] == "say":
                        event = "continue"
                    elif command["op"] == "complete":
                        event = "approved"
                    state = advance_story_playback(graph, state, request_id=state.current_request_id,
                                                   event=event, value=value)
                if scene == RETURN:
                    self.assertEqual("고립된 호위대원" in entrances, bool(option))
                    self.assertIn("부상 포로", entrances)
                else:
                    self.assertEqual(walks, [[16, 14]])
