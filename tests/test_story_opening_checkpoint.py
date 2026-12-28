"""개명 전 첫 장면의 선택을 초기화하거나 대신 결정하지 않는다."""
from copy import deepcopy
from unittest import TestCase

from app import postgres_game_story as story
from app.story_playback import release


class OpeningCheckpointTests(TestCase):
    def test_resume_both_choices_after_speaker_rename(self):
        scene = "CS-GARAM-SC0001"
        checkpoint = dict(
            execution_id=scene, step_id="step-04", sequence=5,
            graph_hash="f3581d695dfe1f7c178bf10c04097b700168520ee117b50dc4d921b70111990f",
            finished_children=[], completed=False, paused=False,
        )
        data = dict(achievementSeasonId="initial", garamPlayback=dict(sceneId=scene, checkpoint=checkpoint))
        original = deepcopy(data)
        view = story.view(data)
        self.assertEqual(view.get("stepId"), "step-04", view.get("status"))
        self.assertTrue(view["requestId"])
        self.assertEqual(view["beatIndex"], 5)
        self.assertEqual([item["id"] for item in view["options"]], ["HOLD_CARGO", "RETIE_ROPE"])
        self.assertEqual(data, original)
        for choice in ("HOLD_CARGO", "RETIE_ROPE"):
            with self.subTest(choice=choice):
                branch = deepcopy(data)
                story.advance(branch, "choice", choice)
                saved = branch["garamPlayback"]
                self.assertEqual(saved["choices"][scene + "/step-04"], choice)
                self.assertEqual(saved["checkpoint"]["graph_hash"], release()[1][scene].digest)
                self.assertEqual(saved["checkpoint"]["sequence"], 6)
                self.assertEqual(story.view(branch)["stepId"], f"step-04-{choice}-1")

        checkpoint["graph_hash"] = "0" * 64
        self.assertEqual(story.view(data)["status"], "CHECKPOINT_MISMATCH")

    def test_both_loading_choices_keep_the_sack_then_show_the_smile(self):
        from app.story_engine import StoryPlaybackState

        scene = "CS-GARAM-SC0001"
        graph = release()[1][scene]
        state = StoryPlaybackState(scene, graph.digest, "step-04", sequence=5)
        for choice in ("HOLD_CARGO", "RETIE_ROPE"):
            data = dict(achievementSeasonId="initial", garamPlayback=dict(
                sceneId=scene, checkpoint=state.save_story_checkpoint()))
            story.advance(data, "choice", choice)
            for number in (10, 10, 11, 12, 12, 12, 11):
                view = story.view(data)
                with self.subTest(choice=choice, step=view["stepId"]):
                    self.assertIn(f"art-{number:03d}", view["illustration"]["url"])
                story.advance(data, story.codes.EVENT_CONTINUE)

    def test_compass_is_put_away_after_the_fourth_reading_turn(self):
        from app.story_engine import StoryPlaybackState

        scene = "CS-GARAM-SC0012"
        graph = release()[1][scene]
        state = StoryPlaybackState(scene, graph.digest, "step-06", sequence=5)
        data = dict(achievementSeasonId="initial", garamPlayback=dict(
            sceneId=scene, checkpoint=state.save_story_checkpoint()))
        view = story.view(data)
        self.assertNotIn("illustration", view)
        turns = view["readingTurns"]
        self.assertGreater(len(turns), 4)
        for turn in turns[:4]:
            self.assertIn("art-065", turn["propImage"]["url"])
        self.assertFalse(any("propImage" in turn for turn in turns[4:]))
        story.advance(data, story.codes.EVENT_CONTINUE)
        next_view = story.view(data)
        self.assertEqual(next_view["stepId"], "step-07")
        self.assertNotIn("illustration", next_view)
        self.assertFalse(any("propImage" in turn for turn in next_view.get("readingTurns", ())))
