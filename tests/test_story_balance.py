"""가람편 조우 발행과 호환 보정이 함께 유지되는지 검사한다."""
from copy import deepcopy
from unittest import TestCase

from app.story_journey import encounter_for_step
from app.story_release import load_release
from scripts.publish_story_balance import update_values


class StoryBalanceTests(TestCase):
    def test_published_encounters(self):
        document, graphs = load_release()
        expected = {
            (9, "step-09"): (63, [(16, 5, 2)]),
            (29, "guards"): (130, [(70, 13, 8), (60, 9, 6)]),
            (147, "command"): (219, [(56, 16, 9), (175, 20, 12)]),
            (234, "wide"): (236, [(56, 16, 9), (207, 23, 12)]),
            (234, "side"): (236, [(56, 16, 9), (207, 23, 12)]),
            (262, "guardian"): (242, [(243, 25, 12)]),
            (341, "fight"): (258, [(268, 27, 12)]),
            (399, "battle"): (269, [(56, 0, 6), (225, 25, 12)]),
            (404, "last"): (250, [(105, 20, 11)] * 3),
        }
        for (number, key), values in expected.items():
            scene = f"CS-GARAM-SC{number:04d}"
            with self.subTest(scene=scene, step=key):
                encounter = encounter_for_step(document["scenes"][scene]["bindings"], graphs[scene].steps[key])
                stats = [unit["combatStats"] for unit in encounter["opponents"]]
                actual = [(s["hp"], s["attack"], s["defense"]) for s in stats]
                self.assertEqual((encounter["recommendedPower"], actual), values)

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
