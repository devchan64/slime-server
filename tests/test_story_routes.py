from unittest import TestCase

from app.story_engine.routes import preview, successor


class RouteTests(TestCase):
    def test_preview_does_not_select_a_branch(self):
        scenes = {
            "start": {"options": {"left": "A", "right": "B"}},
            "left": {"next": "join"},
            "right": {"next": "join"},
            "join": {"routes": {"left": "one", "right": "two"}},
            "one": {},
            "two": {},
        }
        choices = []
        self.assertEqual(preview(scenes, "start", choices), ("start", "left", "join", "one"))
        self.assertEqual(choices, [])
        self.assertIsNone(successor(scenes["start"], choices))
        self.assertIsNone(successor(scenes["join"], choices))
        choices.append("right")
        self.assertEqual(preview(scenes, "start", choices), ("start", "right", "join", "two"))
        self.assertEqual(successor(scenes["join"], choices), "two")

    def test_cycle_and_empty_options(self):
        self.assertEqual(preview({"a": {"next": "a"}}, "a", ()), ("a",))
        self.assertEqual(preview({"b": {"options": {}}}, "b", ()), ("b",))
