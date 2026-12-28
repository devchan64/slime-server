"""가람편 조우 발행과 호환 보정이 함께 유지되는지 검사한다."""
from copy import deepcopy
from unittest import TestCase

from app.story_journey import encounter_for_step
from app.story_release import load_release
from scripts.publish_story_balance import sync_encounters, update_values


class StoryBalanceTests(TestCase):
    def test_crossing_recovery_hint_preserves_party_and_action(self):
        from app.postgres_game_story import release

        doc, graphs = release()
        cases = [
            ("CS-GARAM-SC0017", "step-07", 6, dict(hp=36, attack=11, defense=6)),
            ("CS-GARAM-SC0018", "step-06", 5, dict(hp=39, attack=12, defense=7)),
        ]
        for scene, step, sequence, stats in cases:
            with self.subTest(scene=scene):
                encounter = doc["scenes"][scene]["bindings"]["encounters"]["passive"]
                self.assertEqual(encounter["monsterStats"], stats)
                self.assert_crossing_hint(scene, graphs[scene], step, sequence)

    def assert_crossing_hint(self, scene, graph, step, sequence):
        from app.postgres_game_story import view
        from app.story_engine import StoryPlaybackState

        state = StoryPlaybackState(scene, graph.digest, step, sequence=sequence)
        data = dict(achievementSeasonId="initial", hp=14, hpFractionHundredths=99,
                    healthPrecisionPolicyVersion=1, attributes=dict(body=3, intellect=1, spirit=1),
                    skills=dict(physical_activity=1, longsword_technique=1),
                    garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
        saved = deepcopy(data)
        injured = view(data)
        self.assertEqual(saved, data)
        self.assertEqual(injured["recommendedPower"], 73)
        self.assertEqual([ally["id"] for ally in injured["companions"]], ["raon"])
        self.assertEqual(injured["action"], "BATTLE")
        self.assertIn("15 이상", injured["objective"])
        data.update(hp=15, hpFractionHundredths=0)
        ready = view(data)
        self.assertEqual(ready["objective"], graph.steps[step]["objective"])
        self.assertEqual(ready["requestId"], injured["requestId"])
        data["hp"] = 10
        data["attributes"]["body"] = 1
        self.assertIn("신체", view(data)["objective"])

    def test_monster_publication_changes_only_recommended_power(self):
        doc, _ = load_release()
        current = doc["scenes"]["CS-GARAM-SC0017"]["bindings"]["encounters"]["passive"]
        self.assertEqual(current["monsterStats"], dict(hp=36, attack=11, defense=6))
        before = dict(current, recommendedPower=103)
        raw = deepcopy(before)
        with self.assertRaises(ValueError):
            update_values(raw, before, dict(current, monsterStats=dict(hp=1)))
        self.assertEqual(raw, before)
        update_values(raw, before, current)
        self.assertEqual(raw, current)

    def test_growth_hints_do_not_block_battle(self):
        cases = [
            ("CS-GARAM-SC0011", "step-03", 2, 3, 73, 20),
            ("CS-GARAM-SC0020", "step-05", 4, 4, 87, 25),
            ("CS-GARAM-SC0022", "step-02", 1, 4, 87, 25),
            ("CS-GARAM-SC0029", "guards", 1, 5, 103, 30),
            ("CS-GARAM-SC0030", "step-02", 1, 5, 103, 30),
            ("CS-GARAM-SC0035", "step-08", 9, 5, 103, 30),
            ("CS-GARAM-SC0036", "guards", 6, 5, 103, 30),
            ("CS-GARAM-SC0039", "watch", 14, 5, 103, 30),
            ("CS-GARAM-SC0041", "afterClear", 7, 5, 103, 30),
            ("CS-GARAM-SC0041", "beforeClear", 9, 5, 103, 30),
            ("CS-GARAM-SC0045", "patrol", 1, 5, 103, 30),
            ("CS-GARAM-SC0046", "watch", 16, 5, 103, 30),
            ("CS-GARAM-SC0047", "guard", 13, 5, 103, 30),
            ("CS-GARAM-SC0048", "hall", 14, 5, 103, 30),
            ("CS-GARAM-SC0049", "guard", 12, 5, 103, 30),
            ("CS-GARAM-SC0050", "watch", 4, 5, 103, 30),
            ("CS-GARAM-SC0052", "guard", 16, 5, 103, 30),
            ("CS-GARAM-SC0053", "pursuit", 4, 5, 103, 30),
            ("CS-GARAM-SC0055", "platform", 6, 5, 103, 30),
            ("CS-GARAM-SC0057", "papers", 2, 5, 103, 30),
            ("CS-GARAM-SC0037", "entrance", 3, 5, 103, 30),
            ("CS-GARAM-SC0056", "gate", 2, 5, 103, 30),
        ]
        for scene, step, sequence, level, power, maximum in cases:
            with self.subTest(scene=scene):
                self.assert_growth_hint(scene, step, sequence, level, power, maximum)

    def test_second_battle_keeps_original_objective_when_injured(self):
        from app.postgres_game_story import release, view
        from app.story_engine import StoryPlaybackState

        for scene, step, sequence in [("CS-GARAM-SC0037", "exit", 16), ("CS-GARAM-SC0056", "ramp", 8)]:
            with self.subTest(scene=scene):
                graph = release()[1][scene]
                state = StoryPlaybackState(scene, graph.digest, step, sequence=sequence)
                data = dict(achievementSeasonId="initial", hp=10, attributes=dict(body=5, intellect=1, spirit=1),
                            skills=dict(physical_activity=1, longsword_technique=1),
                            garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
                self.assertEqual(view(data)["objective"], graph.steps[step]["objective"])

    def assert_growth_hint(self, scene, step, sequence, level, power, maximum):
        from app.postgres_game_story import release, view
        from app.story_engine import StoryPlaybackState

        graph = release()[1][scene]
        state = StoryPlaybackState(scene, graph.digest, step, sequence=sequence)
        data = dict(achievementSeasonId="initial", hp=15, attributes=dict(body=level - 1, intellect=1, spirit=1),
                    skills=dict(physical_activity=1, longsword_technique=1),
                    garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
        saved = deepcopy(data)
        low = view(data)
        self.assertEqual(saved, data)
        self.assertEqual(low["recommendedPower"], power)
        self.assertEqual(low["action"], "BATTLE")
        self.assertIn(f"신체를 {level}레벨", low["objective"])
        data["attributes"]["body"] = level
        injured = view(data)
        self.assertIn("휴식", injured["objective"])
        self.assertNotIn("신체를", injured["objective"])
        data["hp"] = maximum
        ready = view(data)
        self.assertEqual(ready["objective"], graph.steps[step]["objective"])
        self.assertEqual(ready["requestId"], low["requestId"])

    def test_tower_departure_rest_hint_follows_health(self):
        from app.postgres_game_story import release, view
        from app.story_engine import StoryPlaybackState

        scene = "CS-GARAM-SC0007"
        graph = release()[1][scene]
        state = StoryPlaybackState(scene, graph.digest, "step-09", sequence=8)
        data = dict(achievementSeasonId="initial", hp=14, attributes=dict(body=2, intellect=1, spirit=1),
                    garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
        saved = deepcopy(data)
        injured = view(data)
        self.assertEqual(data, saved)
        self.assertIn("휴식", injured["objective"])
        data["hp"] = 15
        recovered = view(data)
        self.assertEqual(recovered["objective"], graph.steps["step-09"]["objective"])
        self.assertEqual(injured["region"], recovered["region"])
        # 완전히 회복한 뒤에도 휴식을 끌 수 있도록 장면 옵션은 유지한다.
        self.assertTrue(injured["restBeforeTravel"])
        self.assertTrue(recovered["restBeforeTravel"])

    def test_published_encounters(self):
        document, graphs = load_release()
        expected = {
            (5, "step-07"): (59, [(7, 3, 1), (7, 3, 2)]),
            (9, "step-09"): (59, [(16, 5, 2)]),
            (11, "step-03"): (73, [(24, 5, 4), (16, 5, 2)]),
            (20, "step-05"): (87, [(33, 8, 5), (29, 8, 4)]),
            (22, "step-02"): (87, [(72, 12, 7)]),
            (29, "guards"): (103, [(52, 12, 8), (42, 9, 6)]),
            (30, "step-02"): (103, [(48, 12, 8), (40, 10, 7)]),
            (35, "step-08"): (103, [(44, 11, 9), (36, 10, 8)]),
            (36, "guards"): (103, [(36, 10, 8), (44, 11, 9)]),
            (37, "entrance"): (103, [(34, 11, 8), (29, 10, 7)]),
            (37, "exit"): (103, [(56, 12, 8)]),
            (39, "watch"): (103, [(36, 10, 8), (44, 11, 9)]),
            (41, "afterClear"): (103, [(60, 15, 8)]),
            (41, "beforeClear"): (103, [(60, 15, 8)]),
            (45, "patrol"): (103, [(36, 10, 8), (44, 11, 9)]),
            (46, "watch"): (103, [(36, 10, 8), (44, 11, 9)]),
            (47, "guard"): (103, [(36, 10, 8), (44, 11, 9)]),
            (48, "hall"): (103, [(60, 15, 8)]),
            (49, "guard"): (103, [(36, 10, 8), (40, 10, 9)]),
            (50, "watch"): (103, [(36, 10, 8), (44, 11, 9)]),
            (52, "guard"): (103, [(36, 10, 8), (40, 10, 9)]),
            (53, "pursuit"): (103, [(36, 10, 8), (40, 10, 9)]),
            (55, "platform"): (103, [(36, 10, 8), (44, 11, 9)]),
            (57, "papers"): (103, [(36, 10, 8), (44, 11, 9)]),
            (56, "gate"): (103, [(38, 10, 8), (32, 9, 7)]),
            (56, "ramp"): (103, [(38, 10, 8), (32, 9, 7)]),
            (399, "guard"): (269, [(46, 20, 11), (40, 19, 10), (39, 18, 10)]),
            (147, "command"): (219, [(56, 16, 9), (201, 22, 14)]),
            (234, "wide"): (236, [(56, 16, 9), (217, 27, 13)]),
            (234, "side"): (236, [(56, 16, 9), (217, 27, 13)]),
            (262, "guardian"): (242, [(255, 27, 13)]),
            (341, "fight"): (258, [(281, 27, 13)]),
            (399, "battle"): (269, [(56, 0, 6), (259, 29, 14)]),
            (404, "last"): (250, [(121, 23, 13)] * 3),
        }
        for (number, key), values in expected.items():
            scene = f"CS-GARAM-SC{number:04d}"
            with self.subTest(scene=scene, step=key):
                encounter = encounter_for_step(document["scenes"][scene]["bindings"], graphs[scene].steps[key])
                stats = [unit["combatStats"] for unit in encounter["opponents"]]
                actual = [(s["hp"], s["attack"], s["defense"]) for s in stats]
                self.assertEqual((encounter["recommendedPower"], actual), values)

    def test_rear_guard_publication_keeps_adjusted_defense(self):
        scene = "CS-GARAM-SC0022"
        key = "story-relay-rear"
        step = dict(id="step-02", op="battle", encounter=key)
        raw = dict(recommendedPower=129, opponents=[dict(combatStats=dict(hp=95, attack=14, defense=8))])
        bindings = dict(encounters={key: raw})
        doc = dict(scenes={scene: dict(script=dict(steps=[step]), bindings=bindings)})
        before = encounter_for_step(bindings, step)
        self.assertEqual(before["opponents"][0]["combatStats"], dict(hp=80, attack=12, defense=7))
        after = dict(recommendedPower=87, opponents=[dict(combatStats=dict(hp=72, attack=11, defense=7))])
        registered = deepcopy(doc["scenes"])
        registered[scene]["bindings"]["encounters"][key] = after
        plan = [dict(scene=scene, step=step["id"], before=before, after=after)]
        self.assertEqual(sync_encounters(doc, registered, plan), [(scene, step["id"])])
        self.assertEqual(bindings["encounters"][key], after)
        self.assertEqual(sync_encounters(doc, registered, plan), [])

    def test_only_approved_change_reaches_old_encounter(self):
        raw = dict(recommendedPower=143, opponents=[
            dict(combatStats=dict(hp=74, attack=14, defense=9)),
            dict(combatStats=dict(hp=60, attack=12, defense=6)),
        ])
        previous = deepcopy(raw)
        before = encounter_for_step({"encounters": {"story-record-yard": deepcopy(raw)}}, {"encounter": "story-record-yard"})
        after = deepcopy(before)
        after["opponents"][1]["combatStats"]["attack"] = 10
        update_values(raw, before, after)
        previous["opponents"][1]["combatStats"]["attack"] = 10
        self.assertEqual(raw, previous)
        with self.assertRaises(ValueError):
            update_values(raw, before, after)

    def test_squad_split_preserves_other_fields_and_rejects_conflicts(self):
        member = dict(ko="경비", en="Guard", battleActor="guard", combatStats=dict(hp=30, attack=9, defense=3))
        before = dict(recommendedPower=140, opponents=[member])
        after = dict(before, opponents=[member, dict(member, ko="후위", en="Rear")])
        raw = deepcopy(before)
        update_values(raw, before, after)
        self.assertEqual(raw, after)
        self.assertIsNot(raw["opponents"], after["opponents"])
        for invalid in (dict(after, recommendedPower=150), dict(after, opponents=[member, member]),
                        dict(after, opponents=[member, dict(after["opponents"][1], ward=True)])):
            raw = deepcopy(before)
            with self.assertRaises(ValueError):
                update_values(raw, before, invalid)
            self.assertEqual(raw, before)
