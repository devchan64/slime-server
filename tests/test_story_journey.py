from copy import deepcopy
from unittest import TestCase

from app.story_journey import encounter_for_step, grant_completion, pending
from app.postgres_game_story import release


class JourneyTests(TestCase):
    def setUp(self):
        self.data = dict(achievementSeasonId="initial", cp=0, cpGeneral=0, cpSeasonal=0, sp=0,
                         cpLedger=[], spLedger=[], attributes=dict(body=6, intellect=1, spirit=1),
                         fp=200, fpUpdatedAt=30, fpLoginDate=None, hp=13)

    def test_first_completion_balances_and_retry(self):
        for n in [16, 17, 20, 22, 25, 27, 29]:
            scene = f"CS-GARAM-SC00{n}"
            grant_completion(self.data, scene, 30)
            paid = deepcopy(self.data)
            grant_completion(self.data, scene, 31)
            self.assertEqual(self.data, paid)
            self.assertIsNone(pending(self.data, scene))
        self.assertEqual([self.data[k] for k in ("fp","cp","cpSeasonal","cpGeneral","sp","hp","hpFractionHundredths")],
                         [540,15,15,0,5,30,50])
        for key,total in (("cpLedger",15), ("spLedger",5)):
            entries = self.data[key]
            self.assertEqual(sum(e["amount"] for e in entries), total)
            self.assertEqual(len({e["id"] for e in entries}), len(entries))

    def test_caps_and_skipping_review_or_completed_save(self):
        scene = "CS-GARAM-SC0025"
        for extra in [dict(developerStoryCheckpoint={}), dict(garamPlayback=dict(completedScenes=[scene]))]:
            data = dict(self.data, **extra)
            grant_completion(data, scene, 30)
            self.assertEqual(data, dict(self.data, **extra))
        self.data.update(fp=980, hp=34)
        grant_completion(self.data, scene, 30)
        grant_completion(self.data, "CS-GARAM-SC0029", 30)
        self.assertEqual((self.data["fp"],self.data["hp"]), (1000,35))

    def test_encounter_preview_and_combat_use_the_same_profile(self):
        doc, graphs = release()
        for n, stats in [(22,(119,80,12,7)), (29,(130,70,13,8)), (30,(140,110,16,8))]:
            scene = f"CS-GARAM-SC00{n}"
            bindings = doc["scenes"][scene]["bindings"]
            step = next(s for s in graphs[scene].steps.values() if s["op"]=="battle")
            before = deepcopy(bindings)
            result = encounter_for_step(bindings,step)
            unit = result["opponents"][0]["combatStats"]
            self.assertEqual((result["recommendedPower"],unit["hp"],unit["attack"],unit["defense"]), stats)
            self.assertEqual(bindings,before)

    def test_scene_transition_grants_support_only_on_approved_completion(self):
        from dataclasses import replace
        from app.postgres_game_story import advance, start_story_playback

        scene = "CS-GARAM-SC0025"
        graph = release()[1][scene]
        finish = next(key for key, step in graph.steps.items() if step["op"] == "complete")
        state = replace(start_story_playback(graph, scene), step_id=finish)
        self.data["garamPlayback"] = dict(sceneId=scene, checkpoint=state.save_story_checkpoint())
        with self.assertRaises(ValueError):
            advance(self.data, "continue", now=30)
        self.assertEqual(self.data["fp"], 200)
        advance(self.data, "approved", now=30)
        self.assertEqual(self.data["garamPlayback"]["sceneId"], "CS-GARAM-SC0026")
        self.assertEqual([self.data[key] for key in ("fp", "cp", "sp")], [440, 2, 1])
