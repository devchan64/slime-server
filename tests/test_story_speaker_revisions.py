"""익명화 전 저장을 같은 장면에서만 이어 간다."""
from copy import deepcopy
from unittest import TestCase

from app.story_continuation import restore_progress
from app.story_engine import StoryPlaybackState, start_story_playback
from app.story_playback import release
from app.story_speaker_revisions import SPEAKER_REVISIONS


class SpeakerRevisionTests(TestCase):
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
