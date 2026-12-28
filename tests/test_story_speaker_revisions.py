"""화자 변경 전 저장을 같은 장면에서만 이어 간다."""
from copy import deepcopy
from unittest import TestCase

from app.story_continuation import restore_progress
from app.story_engine import StoryPlaybackState, start_story_playback
from app.story_playback import release
from app.story_speaker_revisions import SPEAKER_REVISIONS


class SpeakerRevisionTests(TestCase):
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
