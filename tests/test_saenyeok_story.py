"""공개 테스트는 별도 원고 없이 작은 가상 장면으로 검증한다."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app import saenyeok_story as story
from app.rule_errors import RuleError


class SaenyeokStoryTest(TestCase):
    def setUp(self):
        self.data = dict(characterStoryId="saenyeok")
        self.scene = dict(lines=[dict(text="시작")], title="표본", chapter="첫 장", grants=["key"])
        self.book = dict(revision="sample", initial=[], items={"key": "열쇠"}, skills={}, decisions=[],
                         scenes={"one": self.scene}, routes=[dict(choices=[], scenes=["one"])],
                         maneuvers=["방어", "회피"], atlas=dict(start=0, places=[
                             dict(name="마을", exits=[1]), dict(name="언덕", exits=[0])]))
        release = patch.object(story, "release", return_value=self.book)
        release.start()
        self.addCleanup(release.stop)

    def move(self, index=0):
        step = story.view(self.data)
        body = SimpleNamespace(stepRequestId=step["requestId"], action=step["options"][index]["id"])
        story.act(self.data, body)
        return body

    def test_compatible_narration_keeps_request_until_action(self):
        self.data[story.PROGRESS] = story.initial(self.book)
        previous = story.view(self.data)["requestId"]
        self.book.update(revision="next", compatibleProgressRevisions=["sample"])
        self.assertEqual(story.view(self.data)["requestId"], previous)
        self.assertEqual(self.data[story.PROGRESS]["revision"], "sample")
        self.move()
        self.assertEqual(self.data[story.PROGRESS]["revision"], "next")

    def test_walk_rejects_teleport_and_stale_input(self):
        self.scene["destination"] = 1
        step = story.view(self.data)
        with self.assertRaises(RuleError):
            story.act(self.data, SimpleNamespace(stepRequestId=step["requestId"], action="walk:9"))
        self.assertNotIn(story.PROGRESS, self.data)
        body = self.move()
        saved = deepcopy(self.data)
        with self.assertRaises(RuleError):
            story.act(self.data, body)
        self.assertEqual(saved, self.data)
        self.assertEqual(story.view(self.data)["location"], "언덕")
        self.move()
        end = story.view(self.data)
        self.assertEqual((end["stage"], end["bag"], end["options"]), ("end", ["열쇠"], []))

    def test_retreat_resets_round_without_advancing(self):
        self.scene.update(party=["동료"], enemy="표본", species="sample",
                          tactics=[dict(threat="단서", hint="다시", counter=i) for i in (0, 1)])
        self.move()
        self.move()
        self.assertNotIn("counter", story.view(self.data))
        for _ in range(3):
            self.move()
        step = story.view(self.data)
        self.assertEqual((step["defeats"], step["turn"], step["completed"]), (1, 1, 0))
        self.move()
        self.move(1)
        self.assertEqual(story.view(self.data)["victories"], 1)

    def test_corrupt_or_changed_save_is_preserved(self):
        for saved in ({}, None, dict(revision="old")):
            self.data[story.PROGRESS] = saved
            self.assertEqual(story.view(self.data)["status"], "CHECKPOINT_MISMATCH")
            with self.assertRaises(RuleError):
                story.act(self.data, SimpleNamespace())
            self.assertIs(self.data[story.PROGRESS], saved)

    def test_review_ends_at_session_change(self):
        self.data[story.REVIEW_GENERATION] = 3
        self.assertTrue(story.session_allowed(self.data, dict(generation=3), None))
        self.assertFalse(story.session_allowed(self.data, dict(generation=4), None))
