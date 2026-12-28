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
