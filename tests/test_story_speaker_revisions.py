"""화자 변경 전 저장을 같은 장면에서만 이어 간다."""
from copy import deepcopy
from unittest import TestCase

from app.story_continuation import restore_progress
from app.story_engine import StoryPlaybackState, start_story_playback
from app.story_playback import release
from app.story_speaker_revisions import SPEAKER_REVISIONS


class SpeakerRevisionTests(TestCase):
    def test_repairer_returns_to_report_the_missing_delivery(self):
        _, graphs = release()
        repairer = graphs["CS-GARAM-SC0079"].steps["s02"]["actor"]
        self.assertEqual(repairer, "수선공23")
        report = graphs["CS-GARAM-SC0089"].steps
        self.assertEqual(report["s02"]["actor"], repairer)
        self.assertIn("지도에 짐을 잃어버린 자리를 짚어 주던 수선공", report["s01"]["text"])

    def test_food_clerk_arrives_ahead_of_the_party(self):
        _, graphs = release()
        for scene, steps in (
            ("CS-GARAM-SC0152", ("s04", "s05", "s10", "s12", "s14", "s17")),
            ("CS-GARAM-SC0160", ("s02", "s13", "s15", "s18", "s20", "s22")),
        ):
            for step in steps:
                self.assertEqual(graphs[scene].steps[step]["actor"], "귀환대 식량 담당58", (scene, step))
        departure = graphs["CS-GARAM-SC0153"].steps
        self.assertIn("먼저 길을 나섰다", departure["s01"]["text"])
        self.assertEqual(departure["s03"]["actor"], "담당59")
        self.assertIn("곡온벌에서 먼저 출발했던", graphs["CS-GARAM-SC0160"].steps["s03"]["text"])
        self.assertEqual(graphs["CS-GARAM-SC0162"].steps["s03"]["actor"], "귀환대 인수 담당218")

    def test_contact_greets_the_returning_party_with_the_same_speaker_key(self):
        _, graphs = release()
        contact = graphs["CS-GARAM-SC0177"].steps["s20"]["actor"]
        self.assertEqual(contact, "연락담당73")
        for step in ("s01", "s09", "s12", "s18"):
            self.assertEqual(graphs["CS-GARAM-SC0185"].steps[step]["actor"], contact, step)

    def test_checkpoint_guard_keeps_identity_in_the_warehouse(self):
        doc, graphs = release()
        guard = graphs["CS-GARAM-SC0005"].steps["step-01"]["actor"]
        self.assertEqual(guard, "검문병2")
        scene = "CS-GARAM-SC0009"
        self.assertEqual(graphs[scene].steps["step-04"]["actor"], guard)
        narration = doc["scenes"][scene]["bindings"]["narration"]
        self.assertEqual(narration["step-08"][1]["actor"], guard)
        self.assertEqual(graphs["CS-GARAM-SC0011"].steps["step-01"]["actor"], "추격조장15")

    def test_previous_dialogue_keeps_position_without_writing_on_read(self):
        doc, graphs = release()
        for scene, revisions in SPEAKER_REVISIONS.items():
            new = revisions[-1]
            graph = graphs[scene]
            self.assertEqual(graph.digest, new, scene)
            step = next(key for key, value in graph.steps.items() if value["op"] == "say")
            state = StoryPlaybackState(scene, new, step)
            for old in revisions[:-1]:
                checkpoint = dict(state.save_story_checkpoint(), graph_hash=old)
                saved = dict(sceneId=scene, checkpoint=checkpoint)
                before = deepcopy(saved)
                self.assertEqual(restore_progress(saved, graph, (doc, graphs)), state)
                self.assertEqual(before, saved)

    def test_unrelated_or_invalid_checkpoint_is_rejected(self):
        scene = "CS-GARAM-SC0061"
        graph = release()[1][scene]
        old, _ = SPEAKER_REVISIONS[scene]
        checkpoint = dict(start_story_playback(graph, scene).save_story_checkpoint(), graph_hash=old)
        for change in (dict(graph_hash="unknown"), dict(step_id="missing"), dict(execution_id="other")):
            with self.assertRaises(ValueError):
                restore_progress(dict(sceneId=scene, checkpoint=checkpoint | change), graph, release())

    def test_dino_introduction_changes_only_the_display_name(self):
        from app import postgres_game_story as story

        scene = "CS-GARAM-SC0328"
        graph = release()[1][scene]
        for step, expected in (("s11", "구출자"), ("s14", "구출자"), ("s17", "디노")):
            with self.subTest(step=step):
                state = StoryPlaybackState(scene, graph.digest, step)
                data = dict(achievementSeasonId=story.story_confirmations.INITIAL_SEASON,
                            garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
                self.assertEqual(story.view(data)["actor"], expected)
                self.assertEqual(graph.steps[step]["actor"], "디노")

    def test_previous_testimony_and_inn_saves_resume_at_the_same_line(self):
        from app import postgres_game_story as story

        _, graphs = release()
        for scene, step, actor in (
            ("CS-GARAM-SC0014", "step-09", "지문"),
            ("CS-GARAM-SC0023", "step-05-REST_IN_TOWN-1", "이든"),
        ):
            for prior in SPEAKER_REVISIONS[scene][:-1]:
                with self.subTest(scene=scene, previous=prior):
                    state = StoryPlaybackState(scene, prior, step, sequence=8)
                    saved = dict(sceneId=scene, checkpoint=state.save_story_checkpoint())
                    data = dict(achievementSeasonId=story.story_confirmations.INITIAL_SEASON,
                                garamPlayback=saved)
                    before = deepcopy(saved)
                    result = story.view(data)
                    self.assertEqual(saved, before)
                    self.assertEqual((result["stepId"], result["actor"]), (step, actor))
                    if scene == "CS-GARAM-SC0014":
                        self.assertNotIn("illustration", result)
                        turns = result["readingTurns"]
                        self.assertEqual(len(turns), 13)
                        for turn in turns[1:4]:
                            self.assertIn("art-077", turn["propImage"]["url"])
                        self.assertFalse(any("propImage" in turn for turn in turns[4:]))
                    story.advance(data, story.codes.EVENT_CONTINUE)
                    checkpoint = data["garamPlayback"]["checkpoint"]
                    self.assertEqual(checkpoint["graph_hash"], graphs[scene].digest)
                    self.assertEqual(checkpoint["step_id"], "end")
                    self.assertEqual(checkpoint["sequence"], 9)

    def test_roadside_rest_resumes_with_raon_and_the_same_pictures(self):
        from app import postgres_game_story as story

        scene = "CS-GARAM-SC0405"
        graph = release()[1][scene]
        for old in SPEAKER_REVISIONS[scene][:-1]:
            state = StoryPlaybackState(scene, old, "s12", sequence=11)
            data = dict(achievementSeasonId=story.story_confirmations.INITIAL_SEASON,
                        garamPlayback=dict(sceneId=scene, checkpoint=state.save_story_checkpoint()))
            for number, art in enumerate((383, 383, 383, 383, 385, 385, 385), start=12):
                before = deepcopy(data)
                line = story.view(data)
                self.assertEqual(before, data)
                self.assertEqual(line["stepId"], f"s{number}")
                self.assertIn(f"art-{art}", line["illustration"]["url"])
                if number == 14:
                    self.assertEqual((line["actor"], line["text"]), ("라온", "그럼. 이만큼이면 돼?"))
                if number == 18:
                    self.assertIn("바위를 짚었다", line["text"])
                    self.assertIn("나란히 앉아", line["text"])
                    self.assertIn("돌이 풀섶으로", line["illustration"]["alt"])
                story.advance(data, story.codes.EVENT_CONTINUE)
                checkpoint = data["garamPlayback"]["checkpoint"]
                self.assertEqual(checkpoint["graph_hash"], graph.digest)
                self.assertEqual(checkpoint["sequence"], number)

    def test_observation_route_preserves_old_positions_but_rejects_new_visits_in_old_saves(self):
        from app.story_continuation import OBSERVATION_PREVIOUS

        doc, graphs = release()
        scene = "CS-GARAM-SC0261"
        graph = graphs[scene]
        for digest in OBSERVATION_PREVIOUS:
            for step in ("s02", "order", "s10", "s14", "toHigh", "toLow", "end"):
                state = StoryPlaybackState(scene, digest, step, sequence=9, completed=step == "end")
                saved = dict(sceneId=scene, checkpoint=state.save_story_checkpoint())
                resumed = restore_progress(saved, graph, (doc, graphs))
                self.assertEqual(resumed.save_story_checkpoint(), dict(saved["checkpoint"], graph_hash=graph.digest))
                self.assertEqual(saved["checkpoint"]["graph_hash"], digest)
            for step in ("visitLow", "visitHigh"):
                checkpoint = StoryPlaybackState(scene, digest, step).save_story_checkpoint()
                with self.assertRaises(ValueError):
                    restore_progress(dict(sceneId=scene, checkpoint=checkpoint), graph, (doc, graphs))
